# Crowd-Confirmed Harvest Ladder — Pump.fun 6h Paper Replay Bot

[![make.fun competition](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/pump-6h-replay-dec13-p291/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750/linjiangyu52-coder/pump-6h-replay-dec13-p291/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-free-paper-replay-top-c7a42750)

A deterministic paper-trading bot for make.fun's `pumpfun-replay` template.
It seeds small positions only in young bonding curves that already show a
real crowd (distinct buyers, buy-dominated flow, meaningful real reserves),
adds on a ladder as reserves prove themselves, harvests into strength, and
cuts positions fast when flow reverses. No clock, no randomness, no network:
every order is a pure function of the hello/batch stream.

Run: `python3 -P -s main.py` (speaks agent-fun/replay/v2 on stdin/stdout).
