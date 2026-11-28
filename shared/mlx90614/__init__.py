"""mlx90614 — NCIR（Melexis MLX90614）の値の受信（App15）。

設計書（HANDOFF §App15）の第一推奨どおり、センサーは CoreS3 の Port A につなぎ、CoreS3 フロントエンド
（firmware/cores3-frontend）が USB CDC で送る JSON の `ncir` を受ける。
  - CoreS3Source  /dev/ttyACM* の CoreS3 から受ける（shared/cores3_bridge）
  - DemoSource    PC で画面を確かめるための疑似データ
"""
from .source import CoreS3Source, DemoSource, find_acm

__all__ = ["CoreS3Source", "DemoSource", "find_acm"]
