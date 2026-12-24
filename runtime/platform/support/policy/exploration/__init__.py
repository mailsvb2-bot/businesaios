"""Canonical policy exploration functions."""

from __future__ import annotations

import math
import random


def boltzmann_choose(scores, temperature: float = 1.0) -> int:
    exps = [math.exp(s / temperature) for s in scores]
    total = sum(exps)
    threshold = random.random() * total
    acc = 0.0
    for idx, value in enumerate(exps):
        acc += value
        if acc >= threshold:
            return idx
    return len(scores) - 1

def curiosity_bonus(prediction_error: float, scale: float = 1.0) -> float:
    return prediction_error * scale

def entropy(probabilities) -> float:
    return -sum(p * math.log(p) for p in probabilities if p > 0)

def epsilon_greedy_choose(best_index: int, action_count: int, epsilon: float) -> int:
    if random.random() < epsilon:
        return random.randrange(action_count)
    return best_index

def add_noise(values, sigma: float):
    return [v + random.gauss(0.0, sigma) for v in values]

def perturb(params, sigma: float):
    return [p + random.gauss(0.0, sigma) for p in params]

def thompson_choose(alpha_beta_pairs):
    sampled = [random.betavariate(alpha, beta) for alpha, beta in alpha_beta_pairs]
    return max(range(len(sampled)), key=lambda i: sampled[i])

def ucb_choose(values, counts, total_steps: int, c: float = 2.0) -> int:
    scored = []
    for i, value in enumerate(values):
        bonus = c * math.sqrt(math.log(max(total_steps, 1) + 1) / max(counts[i], 1))
        scored.append(value + bonus)
    return max(range(len(scored)), key=lambda i: scored[i])

__all__ = [
    "boltzmann_choose", "curiosity_bonus", "entropy", "epsilon_greedy_choose", "add_noise", "perturb", "thompson_choose", "ucb_choose",
]
