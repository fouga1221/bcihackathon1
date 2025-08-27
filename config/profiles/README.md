# profiles ディレクトリ

- ここに**個人キャリブレーション結果**（例: `weights_{user}.json`）を保存します。
- 形式例:
  ```json
  {
    "user": "demo",
    "created_at": "2025-08-16T12:00:00Z",
    "channel_weights": [0.15, 0.55, 0.30],  // O1/Oz/O2 を想定した重み例
    "notes": "Unicorn, 2x12s per freq"
  }
