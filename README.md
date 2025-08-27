作成/変更ファイル一覧

* README.md

```python README.md
# SSVEP Overlay Clicker

> **Hackathon 2025 デモ用**：外部アプリのボタン位置・形状を受け取り、画面オーバーレイで **SSVEP フリック** を提示。脳波でボタンを選択し、同位置へ **クリック注入** します。EEG は **g.tec Unicorn** を使用。設計詳細はキャンバス「SSVEP Overlay Clicker — 設計書（Hackathon 2025）」に準拠。

---

## 概要

- **Overlay Daemon（PySide6/Qt）**：透過ウィンドウにフリックを描画。外部アプリからターゲットを受け取り、決定結果を返却。
- **Decision Service（asyncio）**：Unicorn から EEG を取得 → 前処理 → Welch-PSD → SNR → ヒステリシスで **winner** 判定。
- **Click Injector（OS別アダプタ）**：決定ボタンのスクリーン座標へクリック注入。
- **公開WS API**：`register_app / set_targets / clear_targets / set_mode / decision / cancel / heartbeat`
- **内部WS API**：`active_frequencies`（Overlay→Decision）, `winner`（Decision→Overlay）  
  ※ **新規フィールドは追加しない**

```

\[External App] → (WS JSON) → \[Overlay/QT] ↔ (WS) ↔ \[Decision(SNR)] → \[Click Injector]
↑
\[g.tec Unicorn]

````

---

## 要件

- **Python**: 3.11
- **依存**: PySide6, websockets, numpy, scipy（mne不要）
- **デバイス**: g.tec Unicorn（Python API / DLL 同梱）
- **ディスプレイ前提**: 60 Hz（整数フレーム点滅）
- **SSVEP定数（固定）**: 周波数 `{10, 12, 15, 20, (7.5, 6)} Hz`、窓 `1.5 s`、hop `0.25 s`、SNR閾値 `≈6 dB`、トップ-2位差 `≥1.5 dB`、ヒステリシス `0.3 s`、EOGダブル瞬きでキャンセル

---

## セットアップ

### 1) 依存インストール
Pipenv（推奨）:
```bash
pipenv install --dev
pipenv run python -V  # 3.11.x
````

または venv/pip:

```bash
python -m venv .venv && . .venv/bin/activate  # Windowsは .venv\Scripts\activate
pip install -r requirements.txt  # ない場合は pip install PySide6 websockets numpy scipy
```

### 2) Unicorn SDK 配置（Windows の例）

```
sdk/unicorn/Lib/Unicorn.dll ほか
```

> **重要**：`import UnicornPy` の**前に** `os.add_dll_directory(<.../sdk/unicorn/Lib>)` を実行する実装済み（`decision/adapter_unicorn.py`）。

macOS/Linux はベンダ手順に従って導入（今回は Unicorn 前提）。

---

## クイックスタート

### A. シミュレーション（実機なしデモ）

別プロセスで Overlay → Decision（合成EEG）の順に起動：

```bash
# 1) オーバーレイ + WSサーバ
python -m app.run_overlay

# 2) 合成EEGのDecision
python -m app.run_sim_decision

# 3) ダミーのターゲット送信（任意）
python -m tools.send_dummy_targets --demo basic3
```

### B. 実機 Unicorn でのライブ

```bash
# 1) オーバーレイ
python -m app.run_overlay

# 2) Decision（Unicorn）
python -m app.run_decision --frames 8 --testsignal   # 実機での疎通は --testsignal を外す
```

### C. 外部アプリのサンプル送信

```bash
python -m tools.send_dummy_targets --demo rounded3 --freqs 10 12 15
# クリアのみ
python -m tools.send_dummy_targets --clear
```

> **起動順**：Overlay → Decision を推奨。両者は `ws://127.0.0.1:9414/v1` で接続。

---

## ディレクトリ構成（推奨）

```
ssvep-overlay-clicker/
├─ Pipfile
├─ README.md
├─ app/
│  ├─ run_overlay.py         # Qtオーバーレイ + WSサーバ
│  ├─ run_decision.py        # Unicorn→Decision→WSクライアント
│  └─ run_sim_decision.py    # 合成EEG Decision
├─ overlay/                  # overlay_window, stimulus_renderer, ws_server, telemetry_panel
├─ decision/                 # adapter_unicorn, preprocess, psd, snr, decision_logic, ws_client
├─ click/                    # OS別クリック注入
├─ proto/                    # メッセージdataclass + バリデータ
├─ sim/                      # 合成EEG
├─ config/
│  ├─ config.yaml            # 既定設定
│  └─ profiles/              # 個人キャリブ結果
├─ logs/
├─ sdk/
│  └─ unicorn/Lib/           # Unicorn DLL等
└─ tools/                    # quick_check_unicorn, record_unicorn, send_dummy_targets
```

> すべてのパッケージに `__init__.py` を配置し、**`python -m` 実行**に統一（相対インポート警告の根絶）。

---

## API（要点のみ）

### 外部アプリ → Overlay

* `register_app`
  `{"type":"register_app","app_name":"Demo","pid":12345}`
* `set_targets`
  `{"type":"set_targets","window":{...},"targets":[...], "frequencies":[10,12,15]}`
  形状：`rect` / `rounded` / `circle` / `polygon`
* `clear_targets`
  `{"type":"clear_targets"}`
* `set_mode`
  `{"type":"set_mode","mode":"live"}`  // `"sim"` も可

### Overlay → 外部アプリ

* `decision`
  `{"type":"decision","target_id":"btn_ok","freq":12.0,"confidence":0.83,"rt_ms":2300}`
* `cancel`
  `{"type":"cancel","reason":"double-blink"}`
* `heartbeat`
  `{"type":"heartbeat","ts": 1734380000}`

### Overlay → Decision / Decision → Overlay

* `active_frequencies`
  `{"type":"active_frequencies","freqs":[10,12,15]}`
* `winner`
  `{"type":"winner","freq":12.0,"confidence":0.83,"snr_db":7.2}`

> **注意**：**新規フィールドは追加しない**。仕様に厳密準拠。

---

## 設定（`config/config.yaml` 抜粋）

```yaml
ws.server: { host: 127.0.0.1, port: 9414, path: /v1 }
display.refresh: 60
ssvep.frequencies: [10.0, 12.0, 15.0, 20.0, 7.5, 6.0]
ssvep.window_sec: 1.5
ssvep.hop_sec: 0.25
ssvep.snr.threshold_db: 6.0
ssvep.snr.delta_top2_db: 1.5
safety.blink_cancel.enabled: true
```

---

## 開発ガイド

* **モジュール実行**：`python -m app.run_overlay` / `python -m app.run_decision`
* **絶対インポート**推奨（例：`from decision.decision_logic import ...`）
* **PEP8/型**：未使用import削除、`numpy.typing.NDArray` で配列注釈
* **ログ**：`logs/session_YYYYMMDD.csv`（決定・キャンセル・SNR）

---

## トラブルシュート

* **`UnicornPy` が import できない**
  `sdk/unicorn/Lib` の配置と DLL 依存関係を確認。`adapter_unicorn.py` が `os.add_dll_directory()` を呼ぶ順序で動いているか。
* **macOS でクリックできない**
  「システム設定 > プライバシーとセキュリティ > アクセシビリティ」で Python/ターミナルに権限付与。
* **WS 接続不可**
  `run_overlay` を先に起動。URL は `ws://127.0.0.1:9414/v1`。ポート衝突時は起動引数で変更。
* **SNR が低い/決定しない**
  同時提示数↓、窓長↑、輝度/コントラスト調整、`--testsignal` で経路確認。
* **Wayland（Linux）**
  `xdotool` は X11 前提。必要に応じて XWayland を使用。

---

## 安全配慮

* **光感受性**への注意喚起：低輝度テーマ、面積≤15%、デューティ比低め。
* **緊急停止**：キャンセル（ダブル瞬き / キー）を常時有効。

---

## ライセンス / 謝辞

* **License**: Hackathon 2025 デモ用（後日決定）
* **Thanks**: g.tec Unicorn（デバイス/API）

---

```
::contentReference[oaicite:0]{index=0}
```
