"""Small, hand-written DQN corrections on top of Avellaneda--Stoikov.

PyTorch supplies tensors, automatic differentiation, and Adam.  The replay
buffer, epsilon schedule, target network, Bellman update, action adapter, and
training lifecycle are implemented here rather than delegated to an RL
library.
"""

from __future__ import annotations

import copy
import math
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Mapping, Sequence

import numpy as np
import torch
from torch import nn
from torch.nn import functional as functional

from sim.baseline_mm import (
    AvellanedaStoikovAgent,
    MarketState,
    Quote,
)

STATE_FIELDS = (
    "inventory",
    "time_to_horizon",
    "short_term_volatility",
    "book_imbalance",
    "recent_fill_flow",
)


def _finite(value: float, name: str) -> float:
    converted = float(value)
    if not math.isfinite(converted):
        raise ValueError(f"{name} must be finite")
    return converted


def _positive(value: float, name: str) -> float:
    converted = _finite(value, name)
    if converted <= 0:
        raise ValueError(f"{name} must be positive")
    return converted


def _positive_integer(value: int, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return value


@dataclass(frozen=True, slots=True)
class QuoteCorrection:
    """Discrete center and total-spread corrections measured in ticks."""

    skew_ticks: int
    spread_width_ticks: int

    def __post_init__(self) -> None:
        for name in ("skew_ticks", "spread_width_ticks"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int):
                raise TypeError(f"{name} must be an integer")


DEFAULT_ACTIONS = tuple(
    QuoteCorrection(skew, width)
    for skew in (-3, 0, 3)
    for width in (-1, 0, 2)
)


@dataclass(frozen=True, slots=True)
class StateNormalization:
    """Fixed, training-only scales; no evaluation data are fitted."""

    inventory_scale: float = 20.0
    horizon_scale_seconds: float = 60.0
    volatility_scale: float = 0.014
    fill_flow_scale: float = 6.0
    clip: float = 5.0

    def __post_init__(self) -> None:
        for name in (
            "inventory_scale",
            "horizon_scale_seconds",
            "volatility_scale",
            "fill_flow_scale",
            "clip",
        ):
            object.__setattr__(self, name, _positive(getattr(self, name), name))

    def transform(self, state: MarketState) -> np.ndarray:
        values = np.asarray(
            (
                state.inventory / self.inventory_scale,
                state.time_to_horizon / self.horizon_scale_seconds,
                state.short_term_volatility / self.volatility_scale,
                state.book_imbalance,
                state.recent_fill_flow / self.fill_flow_scale,
            ),
            dtype=np.float32,
        )
        return np.clip(values, -self.clip, self.clip).astype(
            np.float32, copy=False
        )


@dataclass(frozen=True, slots=True)
class DQNConfig:
    """Predeclared hyperparameters for the compact DQN."""

    hidden_size: int = 32
    replay_capacity: int = 50_000
    batch_size: int = 64
    warmup_transitions: int = 1_000
    target_update_interval: int = 250
    gamma: float = 0.99
    learning_rate: float = 3e-4
    epsilon_start: float = 1.0
    epsilon_end: float = 0.05
    epsilon_decay_steps: int = 40_000
    gradient_clip_norm: float = 10.0
    reward_clip: float = 5.0
    seed: int = 8128

    def __post_init__(self) -> None:
        for name in (
            "hidden_size",
            "replay_capacity",
            "batch_size",
            "warmup_transitions",
            "target_update_interval",
            "epsilon_decay_steps",
        ):
            object.__setattr__(
                self, name, _positive_integer(getattr(self, name), name)
            )
        if self.replay_capacity < self.batch_size:
            raise ValueError("replay_capacity must be at least batch_size")
        if self.warmup_transitions < self.batch_size:
            raise ValueError("warmup_transitions must be at least batch_size")
        if self.warmup_transitions > self.replay_capacity:
            raise ValueError("warmup_transitions exceeds replay_capacity")
        gamma = _finite(self.gamma, "gamma")
        if gamma < 0 or gamma > 1:
            raise ValueError("gamma must be in [0, 1]")
        object.__setattr__(self, "gamma", gamma)
        object.__setattr__(
            self, "learning_rate", _positive(self.learning_rate, "learning_rate")
        )
        start = _finite(self.epsilon_start, "epsilon_start")
        end = _finite(self.epsilon_end, "epsilon_end")
        if not 0 <= end <= start <= 1:
            raise ValueError("epsilon values must satisfy 0 <= end <= start <= 1")
        object.__setattr__(self, "epsilon_start", start)
        object.__setattr__(self, "epsilon_end", end)
        object.__setattr__(
            self,
            "gradient_clip_norm",
            _positive(self.gradient_clip_norm, "gradient_clip_norm"),
        )
        object.__setattr__(
            self, "reward_clip", _positive(self.reward_clip, "reward_clip")
        )
        if isinstance(self.seed, bool) or not isinstance(self.seed, int):
            raise TypeError("seed must be an integer")
        if self.seed < 0:
            raise ValueError("seed must be non-negative")


class QNetwork(nn.Module):
    """Two-layer MLP mapping the five declared state fields to action values."""

    def __init__(self, hidden_size: int, action_count: int) -> None:
        super().__init__()
        hidden = _positive_integer(hidden_size, "hidden_size")
        actions = _positive_integer(action_count, "action_count")
        self.layers = nn.Sequential(
            nn.Linear(len(STATE_FIELDS), hidden),
            nn.Tanh(),
            nn.Linear(hidden, hidden),
            nn.Tanh(),
            nn.Linear(hidden, actions),
        )

    def forward(self, state: torch.Tensor) -> torch.Tensor:
        return self.layers(state)


class ReplayBuffer:
    """Fixed-capacity ring buffer with deterministic NumPy sampling."""

    def __init__(self, capacity: int, state_size: int) -> None:
        self.capacity = _positive_integer(capacity, "capacity")
        self.state_size = _positive_integer(state_size, "state_size")
        self.states = np.empty((capacity, state_size), dtype=np.float32)
        self.actions = np.empty(capacity, dtype=np.int64)
        self.rewards = np.empty(capacity, dtype=np.float32)
        self.next_states = np.empty((capacity, state_size), dtype=np.float32)
        self.terminals = np.empty(capacity, dtype=np.float32)
        self._next = 0
        self._size = 0

    def __len__(self) -> int:
        return self._size

    def add(
        self,
        state: np.ndarray,
        action: int,
        reward: float,
        next_state: np.ndarray,
        terminal: bool,
    ) -> None:
        state_array = np.asarray(state, dtype=np.float32)
        next_array = np.asarray(next_state, dtype=np.float32)
        if state_array.shape != (self.state_size,) or next_array.shape != (
            self.state_size,
        ):
            raise ValueError("replay states have the wrong shape")
        if isinstance(action, bool) or not isinstance(action, int) or action < 0:
            raise ValueError("action must be a non-negative integer")
        self.states[self._next] = state_array
        self.actions[self._next] = action
        self.rewards[self._next] = _finite(reward, "reward")
        self.next_states[self._next] = next_array
        self.terminals[self._next] = float(bool(terminal))
        self._next = (self._next + 1) % self.capacity
        self._size = min(self._size + 1, self.capacity)

    def sample(
        self, batch_size: int, rng: np.random.Generator
    ) -> tuple[np.ndarray, ...]:
        batch = _positive_integer(batch_size, "batch_size")
        if batch > self._size:
            raise ValueError("batch_size exceeds replay population")
        indices = rng.choice(self._size, size=batch, replace=False)
        return (
            self.states[indices],
            self.actions[indices],
            self.rewards[indices],
            self.next_states[indices],
            self.terminals[indices],
        )


def corrected_quote(
    base_quote: Quote,
    correction: QuoteCorrection,
    *,
    tick_size: float,
) -> Quote:
    """Apply an action to A--S while preserving a positive continuous spread."""

    tick = _positive(tick_size, "tick_size")
    center = base_quote.reservation_price + correction.skew_ticks * tick
    spread = max(
        tick,
        base_quote.total_spread + correction.spread_width_ticks * tick,
    )
    return Quote(
        reservation_price=center,
        total_spread=spread,
        bid_price=center - spread / 2.0,
        ask_price=center + spread / 2.0,
    )


class LearnedCorrectionAgent:
    """Greedy inference policy for a trained A--S correction network."""

    def __init__(
        self,
        baseline: AvellanedaStoikovAgent,
        *,
        tick_size: float,
        network: QNetwork,
        normalization: StateNormalization,
        actions: Sequence[QuoteCorrection] = DEFAULT_ACTIONS,
    ) -> None:
        if not actions:
            raise ValueError("actions must not be empty")
        self.baseline = baseline
        self.tick_size = _positive(tick_size, "tick_size")
        self.network = network.to("cpu")
        self.network.eval()
        self.normalization = normalization
        self.actions = tuple(actions)
        self.action_counts = np.zeros(len(self.actions), dtype=np.int64)

    def quote(
        self, *, mid_price: float, inventory: int, time: float, horizon: float
    ) -> Quote:
        return self.quote_with_state(
            mid_price=mid_price,
            inventory=inventory,
            time=time,
            horizon=horizon,
            state=MarketState(
                inventory=inventory,
                time_to_horizon=horizon - time,
                short_term_volatility=0.0,
                book_imbalance=0.0,
                recent_fill_flow=0.0,
            ),
        )

    def quote_with_state(
        self,
        *,
        mid_price: float,
        inventory: int,
        time: float,
        horizon: float,
        state: MarketState,
    ) -> Quote:
        if inventory != state.inventory:
            raise ValueError("quote inventory and state inventory disagree")
        state_vector = self.normalization.transform(state)
        with torch.no_grad():
            values = self.network(torch.from_numpy(state_vector).unsqueeze(0))
            action = int(torch.argmax(values, dim=1).item())
        self.action_counts[action] += 1
        base = self.baseline.quote(
            mid_price=mid_price,
            inventory=inventory,
            time=time,
            horizon=horizon,
        )
        return corrected_quote(base, self.actions[action], tick_size=self.tick_size)

    @classmethod
    def from_checkpoint(
        cls,
        path: Path | str,
        baseline: AvellanedaStoikovAgent,
    ) -> LearnedCorrectionAgent:
        payload = load_checkpoint(path)
        network_spec = payload["network"]
        network = QNetwork(
            int(network_spec["hidden_size"]), int(network_spec["action_count"])
        )
        network.load_state_dict(payload["state_dict"])
        normalization = StateNormalization(**payload["normalization"])
        actions = tuple(QuoteCorrection(**item) for item in payload["actions"])
        return cls(
            baseline,
            tick_size=float(payload["tick_size"]),
            network=network,
            normalization=normalization,
            actions=actions,
        )


class DQNTrainer:
    """Stateful training policy with explicit one-step DQN updates."""

    def __init__(
        self,
        baseline: AvellanedaStoikovAgent,
        *,
        tick_size: float,
        config: DQNConfig = DQNConfig(),
        normalization: StateNormalization = StateNormalization(),
        actions: Sequence[QuoteCorrection] = DEFAULT_ACTIONS,
    ) -> None:
        if not actions:
            raise ValueError("actions must not be empty")
        torch.manual_seed(config.seed)
        torch.set_num_threads(1)
        self.baseline = baseline
        self.tick_size = _positive(tick_size, "tick_size")
        self.config = config
        self.normalization = normalization
        self.actions = tuple(actions)
        self.online = QNetwork(config.hidden_size, len(self.actions))
        self.target = QNetwork(config.hidden_size, len(self.actions))
        try:
            neutral = self.actions.index(QuoteCorrection(0, 0))
        except ValueError as error:
            raise ValueError(
                "training actions must include the neutral correction"
            ) from error
        with torch.no_grad():
            self.online.layers[-1].weight.zero_()
            self.online.layers[-1].bias.zero_()
            self.online.layers[-1].bias[neutral] = 1e-3
        self.target.load_state_dict(self.online.state_dict())
        self.target.eval()
        self.optimizer = torch.optim.Adam(
            self.online.parameters(), lr=config.learning_rate
        )
        self.replay = ReplayBuffer(config.replay_capacity, len(STATE_FIELDS))
        self.rng = np.random.default_rng(config.seed)
        self.environment_steps = 0
        self.optimization_steps = 0
        self.episodes = 0
        self.losses: list[float] = []
        self.episode_rewards: list[float] = []
        self.action_counts = np.zeros(len(self.actions), dtype=np.int64)
        self._previous_state: np.ndarray | None = None
        self._previous_action: int | None = None
        self._pending_reward: float | None = None
        self._episode_reward = 0.0

    @property
    def epsilon(self) -> float:
        progress = min(1.0, self.environment_steps / self.config.epsilon_decay_steps)
        return self.config.epsilon_start + progress * (
            self.config.epsilon_end - self.config.epsilon_start
        )

    def begin_episode(self, baseline: AvellanedaStoikovAgent) -> None:
        if self._previous_state is not None or self._pending_reward is not None:
            raise RuntimeError("the previous training episode did not terminate")
        self.baseline = baseline
        self._episode_reward = 0.0

    def quote(
        self, *, mid_price: float, inventory: int, time: float, horizon: float
    ) -> Quote:
        return self.quote_with_state(
            mid_price=mid_price,
            inventory=inventory,
            time=time,
            horizon=horizon,
            state=MarketState(
                inventory=inventory,
                time_to_horizon=horizon - time,
                short_term_volatility=0.0,
                book_imbalance=0.0,
                recent_fill_flow=0.0,
            ),
        )

    def quote_with_state(
        self,
        *,
        mid_price: float,
        inventory: int,
        time: float,
        horizon: float,
        state: MarketState,
    ) -> Quote:
        if inventory != state.inventory:
            raise ValueError("quote inventory and state inventory disagree")
        state_vector = self.normalization.transform(state)
        if self._pending_reward is not None:
            self._finish_transition(
                self._pending_reward, state_vector, terminal=False
            )
            self._pending_reward = None

        if self.rng.random() < self.epsilon:
            action = int(self.rng.integers(0, len(self.actions)))
        else:
            with torch.no_grad():
                values = self.online(torch.from_numpy(state_vector).unsqueeze(0))
                action = int(torch.argmax(values, dim=1).item())
        self._previous_state = state_vector
        self._previous_action = action
        self.action_counts[action] += 1
        self.environment_steps += 1

        base = self.baseline.quote(
            mid_price=mid_price,
            inventory=inventory,
            time=time,
            horizon=horizon,
        )
        return corrected_quote(base, self.actions[action], tick_size=self.tick_size)

    def observe_reward(self, reward: float, *, terminal: bool) -> None:
        observed = _finite(reward, "reward")
        if self._previous_state is None or self._previous_action is None:
            raise RuntimeError("reward arrived before an action")
        if self._pending_reward is not None:
            raise RuntimeError("a reward is already awaiting its next state")
        self._episode_reward += observed
        if terminal:
            self._finish_transition(
                observed,
                np.zeros(len(STATE_FIELDS), dtype=np.float32),
                terminal=True,
            )
            self.episodes += 1
            self.episode_rewards.append(self._episode_reward)
            self._previous_state = None
            self._previous_action = None
            self._episode_reward = 0.0
        else:
            self._pending_reward = observed

    def _finish_transition(
        self, reward: float, next_state: np.ndarray, *, terminal: bool
    ) -> None:
        if self._previous_state is None or self._previous_action is None:
            raise RuntimeError("cannot finish a transition without an action")
        clipped_reward = float(
            np.clip(reward, -self.config.reward_clip, self.config.reward_clip)
        )
        self.replay.add(
            self._previous_state,
            self._previous_action,
            clipped_reward,
            next_state,
            terminal,
        )
        self._optimize()

    def _optimize(self) -> None:
        if len(self.replay) < self.config.warmup_transitions:
            return
        states, actions, rewards, next_states, terminals = self.replay.sample(
            self.config.batch_size, self.rng
        )
        state_tensor = torch.from_numpy(states)
        action_tensor = torch.from_numpy(actions).unsqueeze(1)
        reward_tensor = torch.from_numpy(rewards)
        next_state_tensor = torch.from_numpy(next_states)
        terminal_tensor = torch.from_numpy(terminals)

        predicted = self.online(state_tensor).gather(1, action_tensor).squeeze(1)
        with torch.no_grad():
            next_value = self.target(next_state_tensor).max(dim=1).values
            target = reward_tensor + self.config.gamma * (
                1.0 - terminal_tensor
            ) * next_value
        loss = functional.smooth_l1_loss(predicted, target)
        self.optimizer.zero_grad(set_to_none=True)
        loss.backward()
        nn.utils.clip_grad_norm_(
            self.online.parameters(), self.config.gradient_clip_norm
        )
        self.optimizer.step()
        self.optimization_steps += 1
        self.losses.append(float(loss.detach().item()))
        if self.optimization_steps % self.config.target_update_interval == 0:
            self.target.load_state_dict(self.online.state_dict())

    def inference_agent(
        self, baseline: AvellanedaStoikovAgent | None = None
    ) -> LearnedCorrectionAgent:
        network = QNetwork(self.config.hidden_size, len(self.actions))
        network.load_state_dict(copy.deepcopy(self.online.state_dict()))
        return LearnedCorrectionAgent(
            self.baseline if baseline is None else baseline,
            tick_size=self.tick_size,
            network=network,
            normalization=self.normalization,
            actions=self.actions,
        )

    def restore_online_state(
        self, state_dict: Mapping[str, torch.Tensor]
    ) -> None:
        self.online.load_state_dict(state_dict)
        self.target.load_state_dict(state_dict)

    def checkpoint_payload(
        self, *, training_metadata: Mapping[str, object]
    ) -> dict[str, object]:
        return {
            "format_version": 1,
            "algorithm": "hand_written_dqn",
            "state_fields": list(STATE_FIELDS),
            "network": {
                "hidden_size": self.config.hidden_size,
                "action_count": len(self.actions),
            },
            "normalization": asdict(self.normalization),
            "actions": [asdict(action) for action in self.actions],
            "tick_size": self.tick_size,
            "dqn_config": asdict(self.config),
            "training_metadata": dict(training_metadata),
            "state_dict": copy.deepcopy(self.online.state_dict()),
        }

    def save_checkpoint(
        self,
        path: Path | str,
        *,
        training_metadata: Mapping[str, object],
    ) -> None:
        destination = Path(path)
        destination.parent.mkdir(parents=True, exist_ok=True)
        torch.save(
            self.checkpoint_payload(training_metadata=training_metadata),
            destination,
        )


def load_checkpoint(path: Path | str) -> dict[str, object]:
    """Load and validate the small, tensor-and-primitive checkpoint format."""

    payload = torch.load(Path(path), map_location="cpu", weights_only=True)
    if not isinstance(payload, dict):
        raise ValueError("checkpoint must contain a mapping")
    if payload.get("format_version") != 1:
        raise ValueError("unsupported checkpoint format")
    if payload.get("algorithm") != "hand_written_dqn":
        raise ValueError("checkpoint algorithm is not hand_written_dqn")
    if tuple(payload.get("state_fields", ())) != STATE_FIELDS:
        raise ValueError("checkpoint state fields do not match this implementation")
    network = payload.get("network")
    actions = payload.get("actions")
    if not isinstance(network, dict) or not isinstance(actions, list):
        raise ValueError("checkpoint network or action metadata is missing")
    if int(network.get("action_count", -1)) != len(actions):
        raise ValueError("checkpoint action count is inconsistent")
    return payload
