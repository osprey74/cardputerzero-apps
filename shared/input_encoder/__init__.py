"""input_encoder — Chain Encoder（赤 R / 青 B）の共通入力部品（HANDOFF §1.5・§1.6.1）。

- EncoderAccumulator : フレーム列から回転量と押下回数を貯める純ロジック
- CoreS3EncoderInput : CoreS3 経由（USB CDC・第一推奨）の入力源。抜き差しに追従
- NO_INPUT / steps_from : アプリ側の状態機械で使う小道具

EXT UART 直結（代替）のバックエンドは未実装。
"""
from __future__ import annotations

from .accumulator import NO_INPUT, ROLES, EncoderAccumulator, steps_from, summarize
from .cores3 import CoreS3EncoderInput, find_acm

__all__ = ["NO_INPUT", "ROLES", "EncoderAccumulator", "steps_from", "summarize",
           "CoreS3EncoderInput", "find_acm"]

__version__ = "0.1.0"
