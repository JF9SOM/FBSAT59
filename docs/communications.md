# Communications 機能 詳細設計

> このファイルは [CLAUDE.md](../CLAUDE.md) から分離した詳細ドキュメントです。
> 関連する機能の実装・不具合調査を行う前に必ず読んでください。常時読み込む必要はありません。

---

### Communications 機能（feature/communications ブランチ・v0.2.0 実装済み）

**ディレクトリ構成:**
```
src/
├── comms/
│   ├── aprs/
│   │   ├── engine.py       # APRSEngine — Direwolf/SDR 両パス統合・PTT制御
│   │   ├── parser.py       # AX.25 フレームデコード・APRS パース
│   │   ├── afsk_demod.py   # Bell 202 AFSK 1200 baud デモジュレーター（SDR 受信パス）
│   │   └── direwolf.py     # Direwolf サブプロセス管理・KISS TCP クライアント
│   ├── telemetry/
│   │   └── decoder.py      # テレメトリーフレームデコーダー（JSON 定義ベース）
│   ├── sstv/
│   │   ├── decoder.py      # SstvDecoder — 自前のデコーダー（Robot36/PD120 のみ。Martin/Scottie は非対応）
│   │   └── ssdv.py         # SsdvDecoder — ssdv CLI サブプロセス管理
│   ├── ft4/
│   │   ├── codec.py        # Ft4Codec — ft8_lib ctypes ラッパー（エンコード・デコード）
│   │   ├── scheduler.py    # Ft4Scheduler — 6秒周期タイミング管理（UTC アライン）
│   │   └── qso.py          # Ft4QsoManager — QSO ステートマシン・ft4_log DB 操作
│   ├── cw/
│   │   ├── model_info.py   # モデルパス管理・onnxruntime 検出・ダウンロード URL
│   │   ├── codec.py        # CwDecoder — deepcw-engine ONNX 推論・前処理（CRNN + CTC）
│   │   └── sdr_demod.py    # CwSdrDemod — SDR入力用の専用CW復調スレッド（生IQを購読・48 kHz PCMを出力）
│   └── q65/
│       ├── codec.py        # Q65Codec — libq65 ctypes RX デコーダー（Phase 1）
│       ├── encoder.py      # 純 Python TX エンコーダー — GF(64)・CRC-12・65-FSK 音声合成（Phase 2）
│       ├── scheduler.py    # Q65Scheduler — 15/30/60 秒周期タイミング管理
│       └── qso.py          # Q65QsoManager — QSO ステートマシン・q65_log DB 操作・ADIF エクスポート
├── data/
│   └── telemetry_formats/  # 衛星ごとのバイナリテレメトリーフォーマット定義（JSON）
```

**メニュー: Communications > APRS**（`src/ui/aprs_tab.py`）
- 受信ログ（タイムスタンプ / コールサイン / Via / 内容）
- **Show トグル（平文 ⇔ 生パケット、2026-09-08 実装）**: 局設定行の Baud の右。
  - **平文**（既定）: `src/comms/aprs/humanize.py`（`aprslib` ベース）が MIC-E・圧縮位置・
    メッセージ/ack・オブジェクト・気象・サードパーティ展開・`T#` テレメトリを1行の
    人間可読文にする。シンボル→ラベル・8方位・MIC-E ステータス・ISS 経由注記付き。
    位置には**最寄り都市**（`src/comms/aprs/citylookup.py` ＋ 同梱 GeoNames 抽出
    `src/data/cities15000.tsv.gz`、population≥15000、CC BY 4.0、完全オフライン、
    50km 超は付けない）を「◯◯付近 / near ◯◯」で付加。
    解釈できない型は生の情報フィールドにフォールバック（空行にしない）
  - **生パケット**: オンエアの APRS 情報フィールドをそのまま表示（サードパーティは
    外側のまま＝現状維持）
  - `AprsPacket.plain` を `parse_aprs()` が populate（humanize は遅延 import。
    docs/i18n.md ピットフォール#2 対策で `_N` マーカー＋lookup 時 `_()`）。
    各 `QListWidgetItem` に平文・生の両テキストを `UserRole+1/+2` で保持し、
    トグル切替で既存行も即再描画。選択は `app_settings` の `aprs_display_mode`
  - 回帰テスト: `tests/test_aprs_humanize.py`（実パケット→期待平文を英語で固定。
    座標は aprslib、文面はこのモジュールの設計）
- 入力ソース自動切替: SDR → Bell 202 AFSK 受信専用 / Rig+サウンドカード → Direwolf TX/RX
- **メッセージ送信**: To / Message フォーム + Send ボタン（Rig+Direwolf 接続時のみ有効）
- **自局位置送信**（"Send My Position" グループ）:
  - `Auto-beacon every N min` チェックボックス（1〜60分間隔、ON時即時送信）
  - シンボル選択（Fixed Station `/-` / Mobile `/>` / Balloon `/O` / Antenna `/Y` / Satellite `/S`）
  - Comment テキスト（最大43文字）
  - Send Now ボタン
  - QTH座標を `LocationManager.load_saved()` から自動取得・表示
- **位置付きパケット → 受信ログ行を右クリック「Open in Google Maps」**（2026-09-08 実装）
  - 位置を持つ受信行は `QListWidgetItem` の `UserRole` に `(lat, lon)` を格納
    （`_append_log_item()`）。右クリックメニューが `open_map_url(str)` シグナルで
    `https://www.google.com/maps?q=<lat>,<lon>&z=15` を emit → `MainWindow._open_url_app_mode`
    がアプリモードブラウザの別ウィンドウで開く
  - **旧仕様（世界地図タブへシアン▲でピン表示）は撤去**。地上系APRSは全局が数百km圏に
    密集し「日本の上にポツンと三角」以上の判別ができず実用性が低かったため
    （`WorldMapView.set_aprs_stations()` / `clear_aprs_stations()` / `_draw_aprs_stations()` と
    `AprsTab.aprs_stations_updated` / `aprs_stations_cleared` を削除）
- ADIF エクスポート（.adi ファイル）
- SQLite `aprs_log` テーブルへ自動永続化

**メニュー: Communications > Telemetry**（`src/ui/telemetry_tab.py`）
- AX.25 フレーム受信 → JSON フォーマット定義でフィールドデコード
- 定義なし衛星は生 hex + 衛星名表示
- CSV エクスポート
- SQLite `telemetry_log` テーブルへ自動永続化
- **受信モード切り替え**:
  - **Bell 202 AFSK**: `src/data/telemetry_formats/` にフォーマット定義がある衛星のみコンボで選択可（12機）。Start 押下時 SDR 未接続なら自動接続を試みる
  - **gr-satellites**: インストール済みの場合のみ選択可。gr-satellites がサポートする全衛星（330機以上）をコンボで選択。Start 押下時 SDR に IQ を UDP 転送して gr_satellites サブプロセスを起動
- **衛星コンボ → メインリスト自動連動**: コンボで衛星を選択するとフィルタを「All Satellites」に切り替えたうえでメインの衛星リストでも自動選択
- **トランスポンダー自動選択**: 衛星選択時に description に「TLM」「Telemetry」を含むトランスポンダーを優先選択（なければ AFSK: type=Beacon→mode=AFSK→mode=CW、gr-satellites: YAML 周波数に最近傍）
- **gr-satellites バックエンド**（`src/comms/telemetry/gr_satellites_backend.py`）:
  - `detect_gr_satellites()` — gr_satellites CLI の検出
  - `list_gr_satellites_with_names()` — YAML から (norad, name) リストを返す
  - `get_satellite_info(norad)` — YAML から name・transmitters・frequencies を返す
  - `GrSatellitesBackend(QObject)` — サブプロセス管理・IQ UDP 転送・stdout パース
  - `_UdpIqForwarder` — SDR パイプラインから UDP でサンプルを送信

#### SatNOGS DB へのテレメトリー自動アップロード（Phase 1 実装済み、2026-08-31）

受信したテレメトリーフレームを SatNOGS DB（`db.satnogs.org`）へ自動投稿する機能。
SkyRoof（VE3NEA、GPL-3.0）の `SkyRoof/DSP/SatnogsUploader.cs` を参照実装として移植した。

**プロトコル（SiDS = Simple Downlink Sharing Convention）**:
- `POST https://db.satnogs.org/api/telemetry/`（本番固定。db-dev はプラットフォーム開発用のため使わない）
- `Content-Type: application/x-www-form-urlencoded`、1 フレーム 1 POST、タイムアウト 15 秒、**リトライなし**
- 認証: `Authorization: Token <APIキー>`。**SatNOGS DB は仕様変更で匿名投稿を廃止し API キー必須**
  （未認証だと HTTP 401）。キーは SatNOGS DB アカウントの Settings → API Key で取得する恒久キー
- フォームフィールド（SkyRoof と同一書式）:
  | フィールド | 値 |
  |---|---|
  | `noradID` | NORAD 番号 |
  | `source` | 自局コールサイン（trim + 大文字） |
  | `locator` | 固定文字列 `longLat` |
  | `longitude` | `abs(経度)` 小数4桁 + `E`/`W`（例 `139.6917E`） |
  | `latitude` | `abs(緯度)` 小数4桁 + `N`/`S`（例 `35.6895N`） |
  | `timestamp` | `%Y-%m-%dT%H:%M:%S.fffZ`（UTC・ミリ秒・末尾リテラル `Z`） |
  | `frame` | 生フレームの hex（**FCS 抜きの全 AX.25 フレーム**。KISS / AfskDemodulator が受信した `raw` バイト列そのまま） |
  | `version` | `FBSAT59 <version>` |

**実装（`src/comms/telemetry/satnogs_uploader.py`）**:
- `SatnogsUploader` — `get_satnogs_uploader()` でプロセス全体シングルトン（`comms.log_broadcast` と同じパターン）
- `queue.Queue` + 単一 `threading.Thread` ワーカー（`DopplerWorker` / `Ft4RxCaptureWorker` と同じ「素の Thread」流儀。QThread 非依存＝テストしやすい）
- **SiDS フィールドは GUI スレッド側（`submit()` → `build_submission()`）で全解決**し、ワーカーには
  `(api_key, form_fields)` の完成品だけを渡す。ワーカーは `httpx.post` のみで **SQLite ハンドルを
  スレッドまたぎで一切触らない**（SkyRoof の `Submit` がデコードスレッドで dict を組んでキューへ
  積むのと同じ設計）
- 失敗（401・接続エラー等）はレスポンスボディを `fbsat59.log` に記録するのみ。QSO ログを止めない
  fire-and-forget 原則（`LogBroadcaster` と同じ）
- 設定は `app_settings` の単一 JSON キー `satnogs_upload_settings`（`{"enabled": bool, "api_key": str}`）。
  `load_/save_satnogs_upload_settings(conn)` ヘルパー
- コールサイン・座標は `app_settings`（`callsign` / `observer_location`）から**毎 submit 読み直し**
  （キャッシュしない＝設定変更後の再起動不要）
- 送信ゲート（この全部を満たしたときだけ投稿）: `enabled` / API キー非空 / コールサイン非空 /
  座標取得済み / `norad` が None でない。**CRC ゲートは実装していない** — FBSAT59 が UI に出す
  フレームは AFSK（HDLC CRC-16/CCITT）・Direwolf・gr-satellites（FEC/CRC）いずれも検証済みのため
  （SkyRoof は自前デコーダーが CRC-unknown を出しうるので明示ゲートが要るが、FBSAT59 は
  「受信できた＝検証済み」）

**UI（`src/ui/telemetry_tab.py`、フッター1行）**:
- `[SatNOGS Upload: ON/OFF]`（`QPushButton` + `setCheckable`。ON=緑 `#27ae60` / OFF=グレー
  `#7f8c8d`、白文字。赤は「エラー」色なので単に無効なだけの状態には使わない、ユーザー判断）
- `[API]` — `_SatnogsApiKeyDialog`（案内文 + 平文 `QLineEdit` + OK/Cancel）
- `[SatNOGS ↗]` — `open_satnogs_requested(norad, name)` を emit → `MainWindow._open_in_satnogs`
  （既存の `satnogs_uuid` キャッシュ / バックグラウンド取得を再利用）。`_active_norad()` は
  アクティブなモードのコンボの選択衛星、無ければメインリストの選択にフォールバック
- `Clear Log` を `Export CSV…` の左へ移動（フッターの行数は増やさない、ユーザー要望）
- **gr-satellites モードのときは上記3ボタンを `setVisible(False)` で完全非表示**（`_on_mode_changed()`）。
  Phase 1 は AFSK 経路のみ対応のため
- ON にした時に API キー / コールサイン / 位置が未設定なら `_lbl_status` にヒント表示（送信自体は
  サイレントにスキップ）

**テスト**: `tests/test_satnogs_uploader.py`（Qt 非依存・実ネットワーク不要、fake post_fn）＋
`tests/test_telemetry_tab.py` にフッター UI テストを追加。

#### Phase 2（gr-satellites 経路対応 — 2026-09-04 実装済み）

gr-satellites 経路は `_on_gr_telemetry(text: str)` が **stdout のパース済みテキストしか受け取らず、
生フレームバイト列がパイプラインのどこにも存在しない**ため、Phase 1 では対象外にしていた。

**採用方針**: `gr_satellites` の起動 argv に `--kiss_server <port> --kiss_server_address 127.0.0.1`
を追加し、FBSAT59 側から KISS TCP クライアントで接続してデータフレームごとに生バイト列を取り出す。
**stdout のテレメトリーパース表示（テーブル）は変更していない**（`--kiss_server` は追加の frame
出力シンクであり、`--hexdump` と違って stdout パースを潰さない）。`--hexdump` パース案は
「パース済み表示を潰す」「テキストレイアウトが版差に弱い」ため却下。

**実装**（`src/comms/telemetry/gr_satellites_backend.py`）:
- `_supports_kiss_server(argv_prefix, env)` — `<argv> --help` の出力に `--kiss_server` 文字列が
  含まれるかで判定。結果は argv_prefix ごとにプロセス内キャッシュ（`_kiss_server_supported_cache`）
  し、`start()` のたびに約0.3秒かかる `--help` 起動を毎回走らせない。gr_satellites 3.x（`--kiss_server`
  はあるが `--kiss_server_address` が無い版）等の古いシステムインストールでは `False` になり、
  この場合は `--kiss_server` 系フラグを一切 argv に追加しない（フォールバック。ゲート＋
  `status_changed` に「SatNOGS upload unavailable (gr_satellites too old for --kiss_server)」を
  一言追加するのみで、gr-satellites 自体の動作は妨げない）
- `_KissFrameReader`（素の `threading.Thread`。既存の `_read_stdout` と同じ流儀）— 空きポート
  （`comms.meteor.fft_waterfall.find_free_port()` を再利用）へ 200ms 間隔・約3秒のリトライで接続し、
  `comms.aprs.direwolf._kiss_decode_frames()` をそのまま再利用してデフレーム（型バイト除去の
  薄いラッパーは不要と判明——同関数がすでにデータフレーム判定・アンエスケープ・コマンドバイト
  除去まで行う）。データフレームごとに新シグナル `raw_frame_received: Signal(bytes)` を emit
- `started_norad` プロパティ — サブプロセスは 1 衛星向け起動なので per-frame の NORAD 解決は不要
- `stop()` の順序: **KISS ソケット close → プロセス terminate/wait → stdout reader・KISS reader
  の両スレッド join**（`AudioBridge`/Direwolf と同じ「producer を先に止めないとブロッキング read
  が返らない」教訓）

**`src/ui/telemetry_tab.py`**:
- `_gr_backend.raw_frame_received` → `_on_gr_raw_frame(raw)` を接続。`started_norad` が None
  でなければ `get_satnogs_uploader().submit(self._conn, raw, norad, now)` を呼ぶだけ
  （`_on_ax25_frame()` の AFSK 経路と同型）
- **gr-satellites モードで SatNOGS 3ボタンを隠していた `_on_mode_changed()` の
  `setVisible(False)` を revert**——Phase 2 では gr モードでも投稿対象になるため常時表示

**gr_satellites 自身の `submit_tlm` には任せなかった理由**: `~/.gr_satellites/config.ini` の
`[Groundstation]` にトークン欄が無く API キー必須化後の匿名 SiDS は 401 の可能性が高い／設定が
別ファイルに分散しトグルと不整合／投稿結果が FBSAT59 のログに出ない／トグルと無関係に全衛星を
投稿してしまう、等。

**テスト**: `tests/test_gr_satellites_backend.py`（`_supports_kiss_server` のキャッシュ・フラグ検出・
`start()` への配線・`_KissFrameReader` を実ソケットで検証）、`tests/test_telemetry_tab.py`
（`_on_gr_raw_frame` の転送・gr モードでの表示維持）。

**バンドル版（v5.9.0）でのスモークテスト（2026-09-04、手動）**: `gr_satellites 43803 --udp
--udp_port <port> --iq --samp_rate 48000 --kiss_server <port2> --kiss_server_address 127.0.0.1`
を実行し、KISS TCP ポートへの接続に成功、stdout の起動ログ（`socket_pdu` 警告・
`udp_source: Listening...`）も従来通り出力されることを確認済み。**ただし実信号を復号して
SatNOGS へ実際に POST するところまでの完全な E2E（録音 IQ + 実 gr_satellites）は未実施** —
CI 非対象・手動検証が必要な項目として残っている（AX.25 衛星1機・非 AX.25 衛星1機の録音 IQ で
「KISS ペイロード = 全フレームか」を確認すること）。

**詳細な実装計画は下記「【別添】Phase 2 実装計画詳細（gr-satellites 経路）」を参照（実装済み後の記録として残す）。**

#### 未実装（任意・将来）— 1フレームごとの投稿ステータス記録

現状は投稿の成否を `fbsat59.log` に書くだけで、`telemetry_log` テーブルには記録しない
（Phase 1 では「選択肢A」を採用、ユーザー判断）。UI に「✓ 投稿済み」列を出したい場合は
`telemetry_log` に `satnogs_submitted INTEGER DEFAULT 0` を追加（`rx_offset_hz` と同じ
`ALTER TABLE` パターン）し、ワーカースレッドから成功時に `UPDATE` する必要があるが、
その場合バックグラウンドスレッドからの DB 書き込み（専用コネクション or シグナルで GUI
スレッドへ marshal）が新たに必要になる。`LogBroadcaster` が UDP のみで DB を触らないことで
避けている複雑さなので、要望が出てから追加する。

#### 【別添】Phase 2 実装計画詳細（gr-satellites 経路）

**ステータス**: 2026-09-04 実装済み（手順1〜6・8完了、手順7の完全E2Eのみ手動検証待ち。
上の「Phase 2（gr-satellites 経路対応 — 2026-09-04 実装済み）」参照）。以下は着手時に
書いた計画の原文（実装後もどのような代替案を却下したかの記録として残す）。

##### 1. 方針: `--kiss_server` サイドチャネル

`gr_satellites` の起動 argv に `--kiss_server <port>` を追加し、FBSAT59 側から KISS TCP
クライアントで接続。KISS データフレームごとに生バイト列を取り出して
`SatnogsUploader.submit()` に渡す。**stdout のパース済みテキスト表示（テーブル）は一切
変更しない**。

ローカルの gr_satellites v5.9.0（バンドル版と同一）で確認済みのフラグ:
- `--kiss_server [PORT]` — PORT はフラグの任意位置引数（`--kiss_server 8200`）。別途
  `--kiss_server_port` は無い
- `--kiss_server_address KISS_SERVER_ADDRESS` — バインドアドレス（デフォルト `127.0.0.1`）
- `--kiss_server` は**追加の frame 出力シンク**であり、`--hexdump` と違って stdout の
  テレメトリーパースを潰さない（両立する）

**却下した代替案**:
| 案 | 却下理由 |
|---|---|
| `--hexdump` パース | stdout のパース表示を潰す（テーブルの中身が失われる）。`pdu vector contents =` のテキストレイアウトが gr_satellites 3.x/4.x/5.x で変わり版差に弱い |
| `--kiss_out <file>` + `--kiss_append` | ファイル tail・ローテーション・「BE u64 ms タイムスタンプ前置き KISS 変種」の扱い・後始末が必要 |
| `--zmq_pub` | pyzmq 依存が自 venv 側に増える。KISS は新規依存ゼロ |

##### 2. 変更コンポーネント

**`src/comms/telemetry/gr_satellites_backend.py`**:
- 新シグナル `raw_frame_received = Signal(bytes)`
- `start()`:
  - 空き TCP ポートを動的確保（`comms/meteor/fft_waterfall.py::find_free_port()` と同じ要領）し
    `cmd` に `--kiss_server <port> --kiss_server_address 127.0.0.1` を追加
  - Popen 後、`_KissFrameReader`（**素の `threading.Thread`**。この backend は既に `_read_stdout`
    を素スレッドで回しているので合わせる）を起動。`127.0.0.1:<port>` へ接続リトライ
    （200ms 間隔・約3秒。gr_satellites 側のサーバー起動待ち）→ ストリームを読み、
    **`comms.aprs.direwolf._kiss_decode_frames()` を再利用**して KISS デフレーム →
    データフレーム（type nibble == 0）ごとに `raw_frame_received.emit(bytes)`
  - **接続前にデコードされた最初の数秒分のフレームは失われる**（gr_satellites の KISS サーバーは
    未接続クライアント向けにバッファしない）。Phase 1 と同じく「Start 後のみ」なので許容
- `stop()`: **KISS ソケット close → プロセス terminate → 両スレッド（stdout / kiss reader）を
  join** の順。`AudioBridge`/Direwolf で学んだ「先に producer を止めないとブロッキング read が
  返らない」教訓（本ファイル該当セクション参照）
- `_started_norad: int | None` を保持（フレームの NORAD 帰属に使う。サブプロセスは 1 衛星向け
  起動なので per-frame 解決は不要）

**`src/ui/telemetry_tab.py`**:
- gr 起動パスで `self._gr_backend.raw_frame_received` → `_on_gr_raw_frame` を接続
- `_on_gr_raw_frame(raw: bytes)`:
  ```python
  norad = self._gr_backend.started_norad
  if norad is not None:
      get_satnogs_uploader().submit(self._conn, raw, norad,
                                   datetime.datetime.now(datetime.UTC))
  ```
- **commit `f95bd3b` の「gr-satellites モードで SatNOGS 3ボタンを `setVisible(False)`」を revert**
  （`_on_mode_changed` の可視性ループ + テスト `test_satnogs_controls_hidden_in_gr_satellites_mode`）。
  Phase 2 では gr モードでも SatNOGS 投稿が有効になるため
- `_active_norad()` は既に gr モードで `_combo_gr_sat` を見る実装済み。SatNOGS ↗ リンクも
  そのまま gr 衛星で機能する

**（任意）`telemetry_log` への gr フレーム永続化**: 現状 gr 経路は `telemetry_log` に一切
INSERT していない（`_on_gr_telemetry` は `_append_row` のみ）。生バイトが手に入るので
`_on_gr_raw_frame` で `raw_hex` = フレーム全体として INSERT を追加してもよいが、
**スコープを絞るなら Phase 2 コア（投稿）に含めず別途**。

##### 3. フレームの中身・タイムスタンプ

- **`frame` の中身**: KISS ペイロード = gr_satellites のデフレーマ出力そのまま（AX.25 衛星なら
  AX.25 ヘッダ込み、非 AX.25 なら deframe 後のパケット）。これは gr_satellites 自身の
  `submit_tlm` が SiDS で送るのと同じ内容 → SatNOGS の期待と一致
- **`timestamp`**: `--kiss_server`（プレーン KISS）は RX タイムスタンプを埋めない。
  `received_at` = FBSAT59 の reader がフレームを受け取った壁時計。IQ バッファ + デコードの
  パイプライン遅延（通常 1 秒未満）が乗るが、SkyRoof も submit 時刻（`DateTime.UtcNow`）を
  使っており SatNOGS の許容も緩いので問題なし。より正確にしたければ
  `core.clock_offset.corrected_utcnow()`（FT4/Q65 が使う NTP 補正時計）に **AFSK 経路含め
  両方**そろえる、というのも選択肢（別判断）

##### 4. gr_satellites 版・フラグ可用性

- `--kiss_server` は gr-satellites 3.x から存在。`--kiss_server_address` は 4.x+。バンドル版
  （5.9.0）は全対応
- システム（apt）インストールが古い 3.x の可能性 → `--kiss_server_address` を省略
  （デフォルト `127.0.0.1`）してフォールバック
- backend 初期化時に `gr_satellites --help` の usage 文字列をキャッシュし `--kiss_server` の
  有無を判定（`detect_gr_satellites()` と同じゲート思想）。無ければ Phase 2 配線をスキップし、
  gr モードで「この gr_satellites 版は KISS サーバー非対応のため SatNOGS 投稿不可」を一言表示

##### 5. テスト

| 対象 | 方法 |
|---|---|
| KISS デフレーマ | `comms.aprs.direwolf._kiss_decode_frames()` は既存。gr 由来の型/ポートバイト除去の薄いラッパーを足すならそこを単体テスト（空・エスケープ `DB DC`/`DB DD`・read またぎの部分フレーム・連続フレーム・非データ型の無視） |
| `_KissFrameReader` | `socket` で 127.0.0.1:0 に実サーバーを立て、テスト側から KISS バイト列を書き込み、`raw_frame_received` が正しいバイト列で発火することを検証（`tests/test_log_broadcast.py` の実ソケット方式と同型。Qt 非依存に寄せる） |
| `telemetry_tab._on_gr_raw_frame` | `get_satnogs_uploader` を monkeypatch（Phase 1 テストと同じ）し、起動 NORAD で `submit()` が呼ばれることを検証 |
| エンドツーエンド（実 gr_satellites + 実 IQ） | **CI 非対象**（インストール + サンプル必要）。AX.25 衛星1機 + 非 AX.25 衛星1機の録音 IQ を fixture 化し、手動検証手順として文書化。「KISS ペイロード = 全フレーム（info のみでない）」をここで確認 |

##### 6. スコープ境界

**やる**: gr-satellites 経路の生フレーム → KISS server 経由 SatNOGS 投稿 / gr モード非表示の
revert / デフレーマ + reader のテスト

**やらない（Phase 2 では）**:
- CW テレメトリー → バイト列化（衛星ごとの符号→バイト マッピングが必要、機種依存で重い。
  SkyRoof も CW は投稿しない）
- SSTV / SSDV / FM 音声の投稿（SkyRoof も対象外）
- `telemetry_log` スキーマ変更 / per-frame 投稿ステータス列（引き続き先送り）
- `--kiss_out` ファイルリプレイ

##### 7. リスクと緩和

| リスク | 緩和 |
|---|---|
| KISS サーバーのポート衝突 | 空きポート動的確保。`--kiss_server_address 127.0.0.1` でローカル限定 |
| reader スレッドと stdout スレッドの 2 本化でシャットダウン競合 | `stop()` で「socket close → proc terminate → join ×2」の順を厳守。テストで stop の冪等性・ブロッキング read 解放を確認 |
| 接続前フレームの取りこぼし | 仕様（Phase 1 と同じ「Start 後のみ」）として許容。リトライ接続で起動レースは吸収 |
| バンドル conda-pack 版で KISS サーバーが動くか | 5.9.0 は対応。念のため E2E 手動検証で 1 回確認 |
| 非 AX.25 衛星で KISS ペイロードが info のみだった場合 | E2E 手動検証で「全フレームか」を確認。gr_satellites の submitter と同内容なので基本問題なし |

##### 8. 作業順序

1. `gr_satellites --help` で `--kiss_server [PORT]` / `--kiss_server_address` をバンドル版・
   システム版それぞれで最終確認
2. `_kiss_decode_frames()` の再利用可否確認（型バイト除去の薄いラッパー要否）
3. `GrSatellitesBackend`: `raw_frame_received` シグナル + `_KissFrameReader` + `start()`/`stop()`
   改修 + `_started_norad`
4. デフレーマ / reader の単体テスト
5. `telemetry_tab`: `_on_gr_raw_frame` 配線 + gr モード非表示 revert + テスト
6. `--kiss_server` 非対応版のフォールバック（ゲート + 一言表示）
7. E2E 手動検証（録音 IQ、AX.25 + 非 AX.25 各 1 機）→ 手順を本ファイルに追記
8. 本節を「実装済み」に更新（採用方針・stdout パース維持・非表示 revert を明記）
9. コミット前チェックリスト（`ruff` / `mypy` / `test_rig.py`）→ コミット

##### 9. 規模感

コア（手順 3〜6）は Phase 1 と同程度（新規 reader スレッド + デフレーマラッパー + 配線 +
テスト）。E2E 手動検証（手順 7）に実機の gr_satellites と録音 IQ の準備時間が別途かかる、
というのが Phase 1 との主な違い。

**メニュー: Communications > SSTV / SSDV**（`src/ui/sstv_tab.py`）
- SSTV 受信: 自前デコーダー（Robot36/PD120 のみ。**Martin/Scottie は非対応**、HF 用のため衛星では不要という判断）、SDR audio_ready または sounddevice 入力
- SSDV 受信: AX.25 `raw_frame_received` Signal をタップ → ssdv CLI でデコード
- プログレッシブ画像表示・受信履歴サムネイル・PNG 手動/自動保存
- SQLite `sstv_log` テーブルへ自動永続化
- Radio Control でトランスポンダー説明に「SSTV」「SSDV」「IMAGING」が含まれると自動オープン

**メニュー: Communications > FT4**（`src/ui/ft4_tab.py`）
- **リグ（トランシーバー）必須**。SDR 単体では TX 不可
- 対応入力構成:
  - 標準: リグ + サウンドカード（Rig Settings > Sound Card で設定）
  - 上級: リグ 1（TX）+ SDR（RX）— SDR 接続時に RX Input で切り替え
- デコードメッセージ一覧（UTC / dB / DT / Hz / Message）
- TX クイックボタン: CQ / RST / R+RST / RR73 / 73
- QSO ステートマシン自動進行（IDLE→CALLING→EXCHANGE→CONFIRM→LOGGED）
- デコードメッセージのダブルクリックで応答シーケンス開始。相手コールを取り込んで TX Enable も自動でオンにし、次の送信スロットで送信が始まる（2026-09-28。それ以前は TX Enable を別途押す必要があった）
- SQLite `ft4_log` テーブルへ永続化・ADIF エクスポート
- Radio Control でトランスポンダー説明に「FT4」「FT8」が含まれると自動オープン
- ft8_lib 未インストール時は赤バナー表示・TX Enable 無効化。インストール先: `~/.local/share/fbsat59/ft8lib/`
  - **Help → ft8lib Installation…** でバンドル版を自動ダウンロード・インストール（`src/ui/ft8lib_dialog.py`）
  - CI で `.github/workflows/build-ft8lib.yml` が毎週 kgoba/ft8_lib 最新タグを監視してビルド（Linux/Windows/macOS）

**FT4 拡張デコーダー — libft4wsjt（2026-07-04 実装）**

kgoba/ft8_lib（上記）は作者自身が「マイコン向け軽量参照実装」と明言する通り単一パス・BP（belief propagation）のみのデコーダーで、WSJT-X本家が持つ「3パス信号減算＋BP/OSD（Ordered Statistics Decoding）ハイブリッド復号」を持たない。RS-44の実パスで検証した結果、混雑した帯域ではWSJT-X本家に対し復号局数が大きく劣ることが判明したため、WSJT-X本体の実際のFT4デコードエンジン（`lib/ft4_decode.f90` 以下）を共有ライブラリとして移植した。

- `src/comms/ft4/wsjt_decoder.py`: `Ft4WsjtDecoder` — libft4wsjt ctypes ラッパー（RXのみ。TXは引き続きft8_lib）
- `Ft4Codec.decode_audio()`（`src/comms/ft4/codec.py`）: libft4wsjt 利用可能なら自動的にそちらを使用し、無ければ ft8_lib 単一パス復号にフォールバック。`decode_backend` プロパティで `"wsjtx"` / `"ft8lib"` / `"none"` を判定可能
- `scripts/build_ft4wsjt.sh` + `scripts/wsjtx_bridge/`: WSJT-X ソース（`lib/ft4_decode.f90` とその依存閉包）から `libft4wsjt.{so,dylib,dll}` をビルド。GUI/Qt/ネットワーク層は一切引き込まない
  - 依存閉包は静的解析＋実リンクで確定済み（`lib/ft4/*` の中核 + `lib/ft8/decode174_91.f90`・`osd174_91.f90` 等の LDPC/OSD 共有部 + `lib/77bit/packjt77.f90` 等の共通ユーティリティ）
  - `ft4wsjt_bridge.f90`: `ft4_decode` モジュールのFortranコールバック手続きポインタをC関数ポインタへ橋渡しするbind(C)ブリッジ（自前保守）
  - `normalizebmet.f90`: 本来 FT8 専用の `ft8b.f90` 末尾にのみ定義されているが FT4 側からも呼ばれる小さなサブルーチンを単体ファイルとして抽出・保守（アップストリーム変更時にドリフトする可能性あり、要注意）
  - 新規ネイティブ依存: `libfftw3`（本家と同じFFTW3ベースFFT）・Boost（`crc14.cpp` が `boost::augmented_crc` を使用。header-onlyで`libboost-dev`等で足りる）
- ft8_lib のみ利用可能（libft4wsjt 未インストール）の場合は青バナーで案内表示（TX/RXともブロックしない、情報提供のみ）
- **Help → FT4 Enhanced Decoder Installation…** でバンドル版を自動ダウンロード・インストール（`src/ui/ft4wsjt_dialog.py`）。インストール先: `~/.local/share/fbsat59/ft4wsjt/`
- CI で `.github/workflows/build-ft4wsjt.yml` が毎週 WSJT-X 最新リリースを監視してビルド（Linux/Windows/macOS）
  - **2026-07-05 に3プラットフォーム全て `workflow_dispatch` で実際に走らせグリーン確認済み**（Linux 55秒 / macOS 40秒 / Windows 2分47秒）。CI実装中に発覚した3件の不具合（Apple Silicon Homebrewのインクルード/ライブラリパス・Windows condaソルバーの遅さ・FFTW3ランタイムDLL同梱漏れ）とその対処は本ファイル「CI/CD トラブルシューティング履歴」内「ft4wsjt（libft4wsjt）ビルド固有」を参照
  - `ft4wsjt-bundle` プレリリースタグは既に3プラットフォーム分のアセットが公開済みで、`Help` メニューからのダウンロードが機能する
  - **v0.2.9（2026-07-04 リリース、3プラットフォーム全ビルド成功）でアプリ本体に本機能を含めて公開済み**。`Help > FT4 Enhanced Decoder Installation…` は v0.2.9 以降の AppImage/.exe/.dmg から利用可能
- テスト: `tests/test_ft4_wsjt_decoder.py`（libft4wsjt 未インストール時は skip）。輻輳帯域回帰テストで ft8_lib フォールバックと比較し、弱信号の復号漏れがないことを確認

**実運用でデコード数が伸びなかった問題の原因調査（2026-07-05 判明・修正済み）**

libft4wsjt導入直後、輻輳帯域シナリオのユニットテストではft8_libフォールバックより明確に優れていた
にもかかわらず、実際の受信ではWSJT-X本体が多数デコードできるパスでもFBSAT59はほとんど
デコードできない、という報告があった。調査の結果、原因はlibft4wsjt自体ではなく
`src/comms/audio_device_manager.py`（後述「共有サウンドカードアクセス設計」参照）の
`_resample()`にあった不具合と判明した。

共有入力ストリームは常に48kHzで開かれ、FT4は12kHzを要求する（48000 % 12000 == 0）。この
「割り切れる」ケースはアンチエイリアシングフィルタを一切通さない単純間引き（`chunk[::4]`）を
使っていたため、6kHz以上の帯域のノイズがFT4の復号帯域（200–3000Hz）へ直接折り返し、
実測で約6dB（ノイズパワー換算で約4倍）もノイズフロアを悪化させていた。弱信号デジタルモードに
とって6dBのSNR劣化は致命的で、「WSJT-X本体は同じ音声で多数デコードできるのにFBSAT59は
少数しかデコードできない」という症状と一致する。

このバグは2026-07-04のlibft4wsjt導入より前、2026-07-01の共有サウンドカード実装
（`_resample()`新設）時点から存在しており、ft8_lib単体運用時代から実質的にFT4の弱信号復号を
妨げていた。**libft4wsjt自体の復号性能向上は正しく機能している**（`test_ft4_wsjt_decoder.py`の
ユニットテストは合成音声を直接12kHzでデコーダーに渡すため`_resample()`を経由せず、このバグの
影響を受けていなかった。そのためテストは一貫してパスし続けていた）。

**修正**: `_resample()`の整数比専用高速パス（フィルタなし間引き）を廃止し、非整数比と同じ
`scipy.signal.resample_poly`（アンチエイリアシングFIR内蔵）経路に統一（コミット `c0f92a1`）。
CW Decoder（48000→3200）など、同じ整数比ダウンサンプルを使う他のCommunicationsタブにも
同様に恩恵がある。

**教訓**: 復号エンジン（libft4wsjt）が単体テストで実証済みに優秀でも、その手前の音声パイプライン
（サンプルレート変換）でノイズを注入していれば効果は実運用で見えない。「デコーダーを差し替えても
性能が上がらない」系の報告を受けたら、デコーダー自体だけでなく、音声取り込み・リサンプリングの
経路全体（特に合成テスト音声では素通りしてしまう共有パイプライン）を疑うこと。

**FT4 音声到達確認ツール（2026-07-06 実装）**

上記のアンチエイリアシング修正後もRS-44の実パスで0局デコードという報告があり、調査の過程で
「そもそもFT4タブに正しい音声が届いているか」を確認する手段がRig Settings > Sound Cardの
RXレベルメーターしかなく、しかもそのメーターはデバイスコンボの変更イベント（Refreshボタン等）
でしか再起動しないため開いた直後は無反応に見える、という診断性の低さが判明した。これを受けて
FT4タブ自体に2つの診断機能を追加した。

- **RX Levelメーター**（Configuration行、`src/ui/ft4_tab.py`）: `_audio_callback()` /
  `_on_sdr_audio_chunk()`（既存のRX音声取り込みコールバック）にピークdBFS計算を追加し、
  `level_updated` Signal 経由でQProgressBar+ラベルに反映。タブを開いている間・音声購読が
  アクティブな間は常時ライブ更新される（Rig Settings側のメーターのように再起動操作は不要）。
  色分けは同ファイルの`_start_meter()`と同じ基準（緑<-12dBFS・黄<-3dBFS・赤≥-3dBFS＝クリップ警告）
- **Show Waterfallポップアップ**（`src/ui/ft4_waterfall_dialog.py`・`Ft4WaterfallDialog`）:
  WSJT-X風のスクロール式スペクトログラムを表示する非モーダルダイアログ。`_on_rx_period_ended()`で
  RX期間終了ごとに直前6秒分の音声から`compute_display_spectrogram()`（単純STFT、200〜3000Hz帯）
  を計算し、直近`_HISTORY_PERIODS`（5周期＝30秒）分の履歴に追加して描画。デコードできた局があれば
  その周期の帯域内にのみ白の縦線マーカーを重ねる（履歴全体を貫く線ではない）
  - **軸の向き**: 横軸=周波数（Hz、左が低い）・縦軸=時間（上が最新＝新しい周期が上端に入り、
    古い周期は下へ押し出されてスクロールする。WSJT-Xのウォーターフォールと同じ「水が上から
    下へ流れ落ちる」向き）。目盛りは6秒（1周期）ごと（6s/12s/18s/24s/30s）
  - **2026-07-06、2度の修正を経て現在の設計に到達**:
    1. 初版は目盛り・軸ラベルが一切なく、軸の向きもWSJT-Xと逆（横軸=時間・縦軸=周波数）で
       ユーザーが読み取れないという指摘 → 軸ラベル追加＋WSJT-X慣例（横軸=周波数・縦軸=時間）
       に反転
    2. さらに、6秒ごとに画面全体が別の絵にまるごと差し替わるのは不自然という指摘 →
       `deque(maxlen=_HISTORY_PERIODS)`で複数周期分の生スペクトログラムを保持し、新しい周期を
       毎回連結して描画するスクロール方式に変更。連結時、各周期内のフレーム順序を
       `np.flip(axis=0)`で反転させてから（新しい方＝周期の末尾フレームを先頭に）周期の新しい順に
       つなげる必要がある点に注意 — これをしないと周期境界ごとに時間が0に巻き戻る不連続な
       見た目になる（最初の指摘の「不自然」の直接の原因）
  - **意図的に`codec.compute_waterfall()`とは別実装**: decode用のwaterfall計算は
    `ftx_find_candidates()`向けの time/frequency oversampling・固定小数点レイアウトに
    厳密に依存しており（前述「ウォーターフォール計算」セクション参照）、表示用ヘルパーを
    そこに結合すると誤って触った際にデコード自体を壊すリスクがあるため、完全に独立した
    シンプルな STFT を新設した
  - デコード可否に関わらず更新される（`decode_available`が false でも波形は見える）。
    「音は来ているが実際にFT4のトーンパターンが見えるか」を判断する二次診断として機能する
  - 6秒に1回の描画更新であり、WSJT-Xのような連続リアルタイムウォーターフォールではない
    （履歴を保持したスクロール表示にはなったが、更新頻度自体はRX期間終了時のみ）
  - ダイアログが非表示の間は`isVisible()`チェックで計算自体をスキップ（CPU負荷回避）。
    `hideEvent()`で履歴をクリアするため、別のパスで再度開いたときに無関係な古い音声と
    継ぎ目なく繋がって見えることはない

**RX Levelメーターが実機で振れなかった根本原因と修正（`AudioDeviceManager`のデバイス検証、2026-07-06）**

上記の診断ツール実装後、実機（FTX-1接続）でFT4タブのRX Levelメーターが振れず、Rig Settings
側のメーターは振れる、という報告があった。調査の結果、`soundcard_settings`に保存された
`input_device_index`（PortAudioの数値インデックス）が、保存時点から実機の状態が変わったこと
で**別のデバイスを指すようになっていた**ことが直接の原因と判明した（例: 保存値が指すインデックス
が現在は`max_input_channels=0`の"surround51"を指しており、録音不可能）。

PortAudioのデバイスインデックスはOS再起動やUSBオーディオ機器の抜き差しのたびに並び順が変わり
うる（本ファイル既出の「Linux/PipeWireピニング」設計セクション参照）。Rig Settings側のメーター
は開くたびに`sd.query_devices()`で**その場で再列挙**してデフォルトを選び直すため影響を受けない
が、FT4・CW・SSTV等の各タブは起動時にDBから読んだ**古い数値インデックスをそのまま**
`sounddevice.InputStream(device=N, ...)`に渡していたため、無効化したインデックスに当たると
PortAudioの生の例外（`except Exception as exc: status_label.setText(f"Audio open error: {exc}")`
等）が出るのみで、原因（デバイス番号のズレ）が全く分かりにくいメッセージになっていた。

**修正**: `src/comms/audio_device_manager.py`に`_validate_input_device(device)`を新設し、
`_SharedInputStream._open()`（全Communicationsタブが共有する唯一の入口）内、実際に
`sd.InputStream()`を呼ぶ前に検証する:
- `device=None`（システムデフォルト）は常に許可（検証スキップ）
- `sounddevice.query_devices`が無い環境（テストのフェイクモジュール等）も検証スキップし、
  実際の`InputStream()`呼び出しにエラー判定を委ねる
- インデックスが現在のデバイス一覧の範囲外、または`max_input_channels<=0`の場合は
  `RuntimeError`で「Rig Settings > Sound Cardを開いて入力デバイスを再選択してください」と
  明示するメッセージを送出

`_SharedInputStream.add_subscriber()`側も、`_open()`が例外を送出した場合は追加しかけた
subscriber登録を`pop()`で巻き戻してから re-raise するよう修正（開けなかったストリームに
購読者だけが残る不整合を防止）。この検証は1箇所（`AudioDeviceManager`）に集約されているため、
FT4・CW Decoder・SSTV/SSDV・APRS(Direwolf)・Rig Settingsメーターすべてに同時に効く。

テスト: `tests/test_audio_device_manager.py`の`TestInputDeviceValidation`
（`query_devices()`を返すフェイク`sounddevice`モジュールを使い、範囲外インデックス・
`max_input_channels=0`のデバイス・正常なデバイス・`device=None`・`query_devices`欠如の
5パターンを検証）。

**教訓**: 数値デバイスインデックスをDBに保存して後から使い回す設計は、USB機器の抜き差しや
OS再起動をまたぐと静かに破綻する。「片方のUIでは動くのにもう片方では動かない」という報告を
受けたら、両者が同じ設定値をどう解決しているか（その場で再列挙 vs 保存値をそのまま信用）の
違いをまず疑うこと。

**音声レベル修正後もRS-44高仰角パスでほぼデコードできなかった根本原因と修正
（デコード処理のメインスレッドブロッキング、2026-07-09）**

上記のノイズフロア修正・入力デバイス検証修正に加え、実機（FT-991A）側のPipeWire入力ゲイン
（40%→100%）とリグの`073 DATA OUT LEVEL`（50→80）も是正しRXレベルメーターが適正に振れる
状態になった後も、最大仰角80°のRS-44パス（WSJT-X側では10局以上デコード）でFBSAT59は
1局しかデコードできない、という報告があった。入力音量・デコードエンジン（libft4wsjt）双方が
既に検証済みで問題ないことが分かっていたため、残る説明変数はタイミング関連の不具合だった。

**原因**: `Ft4Tab._on_rx_period_ended()`が`Ft4Codec.decode_audio()`（libft4wsjtの3パス
subtract+BP/OSDデコード）を**Qtメインスレッド上で同期的に**呼び出していた。実測で混雑した
帯域（28局重複）のデコードに約0.4秒かかることを確認済み（本機より非力なGPD MicroPC2の
i3-N300ではさらに長くなる可能性が高い）。この呼び出しは`Ft4Scheduler`のQTimer（100ms周期）
が発火するスロットの中で実行されるため、デコードが長引くとメインスレッド上のQtイベントループ
全体がブロックされ、**スケジューラー自身のタイマーも一緒に停止する**。ブロック中に実際のUTC
時刻は进み続けるため、ブロックが解けて`_tick()`が再開したときには複数の6秒周期境界をまたいで
しまっていることがあるが、`_tick()`の境界検出ロジックは一度に1回の遷移しか処理しない
（`_prev_slot_num`との比較で最新のスロット番号への飛び越えを検出するのみ）。結果として
`_rx_buffer.clear()`（新周期のRX開始）が実際のUTC境界より大幅に遅れて実行され、以降の周期の
音声バッファが本来の6.048秒窓からズレた・短縮された内容になり、その後の周期のデコードも
連鎖的に劣化する。WSJT-Xは別プロセスとして動作しデコードもメインスレッドをブロックしないため
この問題を持たず、同じ音声から多数デコードできていた。

**修正**: `src/ui/ft4_tab.py`に`_RxDecodeWorker`（`_TxWorker`と同じ、素の`threading.Thread`で
動かすQObjectワーカー）を新設し、`decode_audio()`をバックグラウンドスレッドで実行するよう変更。
完了は`done: Signal(object, object)`（messages, audio）でメインスレッドに戻し、テーブル表示
（`_display_decoded()`）とウォーターフォール描画（Qt GUI操作のためメインスレッド必須）はそこで
行う。`Ft4Tab._decode_busy`フラグで、前の周期のデコードが終わっていない間は新しいデコードを
開始せず（該当周期は諦めてウォーターフォールだけ更新）、libft4wsjtブリッジのFortranモジュール
レベル`save`変数（`ft4wsjt_bridge.f90`の`g_c_callback`/`g_user_data`/`g_decoder`、非再入）へ
同時に2つの呼び出しが入ることも防いでいる。

**教訓**: 「6秒ごとに正確に境界を検出する」設計は、その境界検出自体を担うタイマーと同じ
イベントループ上で重い処理（特にネイティブライブラリのブロッキング呼び出し）を実行すると、
処理時間がそのままタイミング誤差としてシステム全体に伝播する。WSJT-Xのような外部の別プロセス
との比較で「入力音声・デコードエンジンは同じはずなのに自分のアプリだけ極端にデコード数が
少ない」という症状が出たら、デコード呼び出し自体がUIスレッド上でどれだけの時間専有している
か、そしてそれが自分自身の時刻管理（スケジューラー）を巻き込んでいないかを疑うこと。

**FT4専用デコードタイミングログ（2026-07-10 実装）**

上記のスレッド化修正後、実測した0.4秒という所要時間は開発機での単体テスト値であり、実運用
（衛星追尾・World Map/Radar/Dashboard描画・Autotrackポーリング等が同じCPUを奪い合っている
状態）でも同程度かは別問題、という指摘があった。共有アプリケーションログ（`fbsat59.log`）は
Qt/リグ/追尾関連のメッセージで埋もれて追いにくいため、FT4専用の別ログファイルを新設した。

- `src/comms/ft4/decode_log.py`: `get_ft4_decode_logger()` — `fbsat59.log`と同じ
  ディレクトリ（`platformdirs.user_log_dir("FBSAT59", "FBSAT59")`）に`ft4_decode.log`として
  出力。`logger.propagate = False`で共有ログ・stderrには一切流れない
- `_RxDecodeWorker.run()`（`src/ui/ft4_tab.py`）が`decode_audio()`の前後で`time.monotonic()`を
  取り、1周期ごとに`decode audio_len=6.05s duration=0.42s messages=3`の形式で記録
- `_decode_busy`により周期がスキップされた場合も
  `decode SKIPPED (previous decode still running) audio_len=6.05s`として記録され、
  実運用でどれだけの頻度で諦めが発生しているかが分かる
- 実際の`duration`が6秒に対してどの程度の余裕があるか、`SKIPPED`の発生頻度がどの程度かを見て、
  スレッド化だけで十分か、それともサブプロセス化（WSJT-Xの`jt9`ヘルパーと同等の別プロセス方式。
  重複デコードが安全に同時実行できる利点があるが、フリーズドバンドル内での自己再起動・IPC・
  プロセス管理が追加で必要になる）まで必要かを次回のパスで判断する

**このログが暴いた、より根本的な別バグ — 毎周期の半分しかデコードを試みていなかった
（`Ft4Scheduler`のRXスロット限定トリガー、2026-07-10 発見・修正）**

デコードのスレッド化・レベル調整・ノイズフロア修正をすべて終えた後も、最大仰角45°のRS-44パス
（強く聞こえていたにも関わらず）で2局しかデコードできない、という報告があった。上記の専用
ログ（`ft4_decode.log`）を確認したところ、`duration`は0.03〜0.4秒程度で常に余裕があり
`SKIPPED`もほぼ皆無だったが、**ログの行間隔が常に6秒ではなく12秒だった**（例:
`14:38:00`→`14:38:12`→`14:38:24`）。これは「デコードが間に合わず諦めている」のではなく、
**そもそも毎周期の半分がデコード自体を試みていない**ことを意味していた。

**原因**: `Ft4Scheduler`（`src/comms/ft4/scheduler.py`）はFT4の6秒スロットを偶数/奇数で
交互に割り当て、`tx_even`設定に基づき各スロットを「TXスロット」「RXスロット」に分類していた。
旧`rx_period_ended`シグナルは**RXスロットの終わりでしか発火せず**、`Ft4Tab._on_period_changed()`
も**RXスロットの開始時にしか`_rx_buffer.clear()`していなかった**。つまりTXスロットの間に
録音された6秒分の音声は、次のRXスロット開始時のバッファクリアで**一度もデコードされずに
毎回黙って捨てられていた**。

これはFT4プロトコルの理解として誤りだった。`tx_even`が決めるのは「**自局が送信して良い**
スロットパリティ」だけであり、他局がどちらのパリティで送受信しているかとは無関係（QSOを
最初に呼びかけた側が偶数・応答した側が奇数、等でパリティが決まるため、CQを出す局・応答する局は
両方のパリティに散らばる）。送信していない（モニターのみ、あるいはTX Enable OFF）局は、
**両方のパリティを毎回デコードする**必要がある。WSJT-Xは送信していない間は常に6秒ごとに
デコードしており、この「半分だけ聞く」制限は持たない。

**修正**:
- `Ft4Scheduler.rx_period_ended` → `period_ended`にリネームし、TX/RXスロットの区別なく
  **毎回のスロット境界で無条件に発火**するよう変更
- `Ft4Tab._on_period_changed()`も`_rx_buffer.clear()` + `_start_audio_capture()`を
  TX/RXスロットの区別なく**毎回実行**するよう変更（自局の送信トリガー判定はそのまま
  `is_tx and self._tx_enabled`の条件で残す）
- `Ft4Tab._on_rx_period_ended()` → `_on_period_ended()`にリネーム（挙動の変化に合わせて）

この修正により、モニター時（TX Enable OFF、既定状態）のデコード試行回数は理論上**2倍**になる。

**教訓**: TX/RXタイミングスケジューラーで「自局の送受信スロット」の概念を、そのまま
「復号対象にすべき音声かどうか」の判定に流用すると、送信していない側のスロットの活動を
まるごと取りこぼす。プロトコル上の「送信して良いタイミング」と「復号すべきタイミング」は
別の概念として扱うこと——特にFT4/FT8のような、QSO開始側と応答側でスロットパリティが
入れ替わるプロトコルでは、モニター動作は常に全スロットを対象にする必要がある。

**スケジューラー発火遅延ログ（2026-07-10 追加）**

毎スロットデコードに修正した後も、強信号のパスで期待したほど局数が伸びない場合に備え、
「デコード自体は速いが、そもそも周期の境界検出自体がメインスレッドの混雑で遅れているのでは
ないか（衛星追尾・ドップラー計算・Dashboard/World Map/Radar描画等との競合）」という仮説を
検証するため、`Ft4Scheduler._tick()`（`src/comms/ft4/scheduler.py`）にも`ft4_decode.log`への
記録を追加した。

- スロット境界を検出した瞬間（`self._prev_slot_num != slot_num`）に、同じ`ft4_decode.log`へ
  `scheduler boundary_lag=0.030s slots_missed=0 slot=333334`の形式で記録
  - `boundary_lag`: 検出時点で本来の境界時刻から何秒経過していたか（`now % 6.0`）。
    QTimerの分解能（100ms）を大きく超えていれば、メインスレッドが何かに占有されている証拠
  - `slots_missed`: 直前の`_tick()`呼び出しから今回までの間に、6秒境界を何回分まるごと
    飛び越えたか（0が正常。1以上なら、その間の1周期以上の音声が録音バッファの管理から
    完全に外れていたことを意味する — メインスレッドがまるまる6秒以上ブロックされていた
    場合に発生する、今回のデコードスレッド化前に実際に起きていたのと同種の障害）
- `decode audio_len=...`ログと同じファイル・同じタイムスタンプ精度で交互に記録されるため、
  「この周期はデコードに時間がかかったのか、それとも境界検出自体が遅れていたのか」を
  1つのログファイル内で突き合わせて判断できる

**実測: 12秒周期(旧)でも`audio_len`が5.1〜7.0秒の間で約60秒周期の「うなり」を示した
（`main_window`側1秒ハートビートの計測ログ追加、2026-07-10）**

上記2つの修正後の実ログを解析したところ、`decode audio_len=...`の値が本来の約6.05秒付近に
揃わず、5.1秒台（短い）・6.9秒台（長い）を挟みながら約60秒周期で規則的に変動していることが
判明した（例: 5.26→6.05→6.93→6.04→6.05→5.14→…の5行・60秒サイクルの繰り返し）。録音バッファの
開始・終了が本来の6秒境界からズレている直接証拠であり、信号強度やデコードエンジンの性能とは
無関係にデコード失敗を引き起こしうる。

有力な容疑者として`MainWindow._on_tick()`（`src/ui/main_window.py`、1秒周期のQTimer、
FT4スケジューラーと同じメインスレッドで動作）を特定した。衛星位置・ドップラー計算
（`_update_selected_satellite()`）に加え、5回に1回（5秒ごと）`_update_world_map()`、さらに
`_check_notifications()`・`_check_autotrack()`・`_update_rig_web_state()`・
`_detail_panel.refresh_freq_mirror()`をまとめて実行している。QTimerは「前回のコールバックが
終わってから次のintervalを数える」方式のため、1回あたりわずかな超過時間が毎回蓄積し、
6秒（FT4周期）・60秒（10周期）スケールで観測された「うなり」と時間スケール的に整合する
仮説として、`_on_tick()`自体にも同じ`ft4_decode.log`への計測ログを追加した:

- `main_window tick duration=0.085s map_updated=True`の形式で**毎回**（1秒ごと）記録
  （閾値を設けず全件記録: 単発の突出ではなく複数回にわたる小さな超過の蓄積が原因という
  仮説を検証するため、平均値も見られるようにする必要があった）
- `map_updated`で、5秒に1回の重い地図更新を含む回とそれ以外を区別できる
- `src/ui/main_window.py`は本来FT4専用ではないが、この調査に限定した一時的な計測のため、
  あえて`comms.ft4.decode_log`を直接importしている（**調査終了後は削除予定**）
- `scheduler boundary_lag=...`ログと突き合わせることで、「FT4の境界検出が遅れた瞬間に
  `_on_tick()`が実際に長く／頻繁に動いていたか」を直接相関確認できる

**RX音声取り込み・周期区切りをQtメインスレッドから完全に独立させる
（`Ft4RxCaptureWorker`、2026-07-10 実装）**

上記の一連の調査（デコードのスレッド化・毎周期デコード化・`boundary_lag`ログ）を経てもなお、
`MainWindow._on_tick()`（1秒周期・衛星追尾/ドップラー計算/5秒ごとの地図更新等）がFT4の
`Ft4Scheduler`と同じQtメインスレッド（単一のイベントループ）を共有している限り、
「`_on_tick()`が実行中の間はFT4側のQTimerも処理を待たされる」という構造的な問題は残る
という指摘があった。調査の結果、根本的な解決には「RXバッファの区切り判定・クリア・読み取り」
という一連の処理そのものをQtのイベントループから完全に切り離す必要があると判断した。

**設計**: `src/comms/ft4/rx_capture.py`の`Ft4RxCaptureWorker`が、RX音声バッファの所有権を
`Ft4Tab`から引き取り、`threading.Thread`上で`time.sleep()`ベースの精密な待機ループを
独自に回す（QTimerの100msポーリングではなく、次のUTC 6秒境界まで直接スリープするため
理論上ミリ秒未満の精度が出る）。

- `push_audio(chunk)`: 音声コールバックスレッド（サウンドカード or SDR）から呼ぶ。
  `threading.Lock`で保護された内部リストにチャンクを追加するだけ
- `start()`/`stop()`: 専用スレッドを起動/停止。起動直後に次のUTC 6秒境界まで一度スリープ
  してから本格的な蓄積を始めるため、最初の周期が中途半端なオフセットから始まらない
- 6秒ごとに目覚めると、その場でバッファをスナップショット・クリアし、`on_period`コールバックを
  **このスレッド自身から**呼び出す。Qtのウィジェットには一切触れない設計
- 呼び出し元が処理落ちして`time.sleep()`が0以下になった場合（プロセスのサスペンド等）は、
  過去分をまとめて発火させず現在時刻から再同期する（`slots_missed`の考え方をここでも踏襲）
- 同じ`ft4_decode.log`に`capture boundary_lag=0.000s`の形式で毎周期記録し、
  `Ft4Scheduler`側の`boundary_lag`と直接比較できるようにした

**`Ft4Tab`側の変更**:
- `_rx_buffer`（`Ft4Tab`が直接所有していたリスト）を廃止。`_audio_callback`/
  `_on_sdr_audio_chunk`は`self._rx_capture.push_audio(chunk)`を呼ぶだけになった
- `_on_capture_period(audio)`（新設） — `Ft4RxCaptureWorker`のスレッドから呼ばれる
  （**Qtメインスレッドではない**）。デコード可否・`_decode_busy`の判定はスレッドセーフな
  プレーンなPython操作のみなのでそのまま実行できるが、ウォーターフォール更新
  （QPainter/QPixmap操作）は必ずメインスレッドで行う必要があるため、新設した
  `period_skipped: Signal(object)`経由でメインスレッドの`_on_period_skipped()`に
  委譲する（Qtのシグナル/スロットは送信元のスレッドに関わらず、受信側QObjectのスレッドへ
  自動的にキュー配送されるため、これだけで安全）
- `_on_period_changed(is_tx)`（`Ft4Scheduler`の`period_changed`シグナル、引き続きQTimer駆動）
  は**自局の送信判定のみ**に役割を縮小。RXバッファのクリア・音声取り込み開始は完全に削除
- `Ft4Scheduler.rx_period_ended`改め`period_ended`シグナルも、接続先がなくなったため削除
  （`Ft4Scheduler`自体は引き続きTX判定・カウントダウン表示用にQTimerで動作し続ける。
  `boundary_lag`ログ自体は比較用診断として残した）
- `Ft4RxCaptureWorker`の起動/停止は`Ft4Scheduler`と1対1で連動させた
  （`_start_scheduler()`内で`self._rx_capture.start()`も呼ぶ。`closeEvent`/
  `_on_rig_disconnected`双方で`stop()`も対で呼ぶ）

**残る主要スレッド構成**: 音声コールバックスレッド（PortAudio/SDR、既存）→
`Ft4RxCaptureWorker`スレッド（新設、周期区切り判定）→ `_RxDecodeWorker`スレッド
（既存、実際のデコード）→ Qtメインスレッド（テーブル・ウォーターフォール等の表示更新のみ）。
Qtメインスレッドが関与するのは最後の表示更新だけであり、音声取り込み・周期区切り・
デコードという時刻精度が重要な経路には一切関与しない。

テスト: `tests/test_ft4_rx_capture.py`（実際に`threading.Thread`を動かし、`_PERIOD_S`を
短縮した上で複数周期の発火・空周期でコールバックが呼ばれないこと・`stop()`後に発火が
止まること・`start()`の冪等性・複数スレッドからの同時`push_audio()`が安全であることを検証。
Qtイベントループ・実オーディオデバイス不要）。

**世界地図更新（`_update_world_map()`）の負荷軽減 — 二重計算の解消＋非表示中の停止
（2026-07-10 実装）**

FT4のRXタイミング独立化後の実測ログで、`main_window tick duration`が地図更新を含む回
（5回に1回）だけ毎回1.0〜1.4秒かかっていることが判明した（前述「実測: main_windowティック
計測ログ」セクション参照）。原因は衛星フィルターが「All Satellites」相当（`is_hidden=0`で
1671機）になっているとき、`_update_world_map()`が毎回この全機について軌道計算をしていたこと。
特にFT4タブのQuick Comm Controlで衛星を選ぶと、`_on_comms_satellite_requested()`が自動的に
フィルターを「All Satellites」に切り替える仕様（前述「Comms Quick Panel 設計」参照）のため、
通信タブ使用中もこの重い計算が動き続けていた。

**根本原因1: 衛星ごとに位置計算を2回行っていた**

`_update_world_map()`は衛星1機ごとに`subpoints()`（内部で`subpoint()`→緯度経度用）と
`self._engine.observe()`（方位角・仰角用、オートトラックキャッシュ目的）を別々に呼んでおり、
それぞれが独立に`sat.at(t)`（SGP4伝播）を実行していた。同一時刻の同一衛星の位置を2回計算する
無駄が生じていた。

**修正1**: `core/engine.py`に`SatelliteEngine.observe_multi_with_subpoints()`を新設。
衛星ごとに`sat.at(t)`を1回だけ呼び、その`geocentric`から`wgs84.subpoint_of()`（緯度経度）と
`geocentric - ground_station.at(t)`（地心位置の差分によるトポセントリック位置、`.altaz()`で
方位角・仰角を導出）の両方を導出する。地上局自身の位置（`ground_station.at(t)`）もループの
外で1回だけ計算するよう変更（衛星に依存しないため）。数値は既存の`subpoint()`+`observe()`の
組み合わせと完全一致することを固定時刻での比較で確認済み（`tests/test_engine.py`の
`test_observe_multi_with_subpoints_matches_separate_calls`）。実測で1671機のループが
約0.84秒→約0.21秒（約4倍高速化）。

**根本原因2: 地図が実際に表示されていなくても毎回計算していた**

世界地図の内容を実際に描画しているのは「Dashboard」タブ（ズーム地図埋め込み）と
「World Map」タブの2つだけだが、`_update_world_map()`は`_on_tick()`から5秒ごとに
無条件で呼ばれており、Radar・Pass Chart・Radio Control・SDR Control・FT4含む通信タブが
アクティブな間も同じ重い計算が走り続けていた。

**修正2**: `_update_world_map()`を「軽い部分」（観測地点座標の`_pass_list`等への伝播、
毎回実行）と「重い部分」（衛星ごとの位置計算＋地図描画、`_is_map_tab_active()`が
`True`のときだけ実行）に分離。`_is_map_tab_active()`は`self._tab_widget.currentWidget()`
が`self._dashboard_view`または`self._world_map`かどうかを判定するだけの単純なヘルパー。
`_update_world_map()`は重い部分を実行したかどうかを`bool`で返すようにし、`_on_tick()`の
`map_updated`診断ログにもこの実際の実行有無を反映する。

`_on_tab_changed()`にも、Dashboard/World Mapへ切り替えた瞬間に`_update_world_map()`を
即座に1回呼ぶ処理を追加。次の5秒tickを待たずに最新状態を表示するため（切り替え直後に
古いスナップショットが一瞬表示されるのを防ぐ）。

**効果**: 地図が実際に見られているときの計算コストは約4分の1（二重計算解消）、
見られていないとき（FT4タブ使用中など）はほぼゼロになる。ドップラー補正
（`_update_selected_satellite()`）は同じ`_on_tick()`内で地図更新の直後に呼ばれているため、
これによりドップラー更新の間隔がより安定することも期待できる（引き続き検証中）。

テスト: `tests/test_engine.py`に`observe_multi_with_subpoints()`のテストを2件追加
（未知NORADが結果に含まれないこと・既存の`subpoint()`+`observe()`と完全一致すること）。

**「All Satellites」フィルター時は地図更新間隔を60秒に延長（2026-07-10 追加）**

`_is_map_tab_active()`によるスキップは「地図タブが見えているか」だけを見ており、
Dashboard/World Map表示中に「All Satellites」フィルター（1671機程度）を選んでいる場合は
引き続き5秒ごとに重い計算が走っていた。1000機超の点は地図上でどれがどれか判別できず、
5秒間隔の意味がそもそも薄いという指摘を受け、`MainWindow._on_tick()`内で
`self._filter_combo.currentText() == "All Satellites"`のときだけ更新間隔を
`_MAP_UPDATE_INTERVAL_ALL_SATELLITES`（60）ティック＝60秒に切り替えるようにした
（通常フィルター時は`_MAP_UPDATE_INTERVAL`＝5のまま）。`_map_tick_counter`は共通のまま
比較先のしきい値だけ動的に切り替えているため、フィルターを途中で変更してもカウンター自体の
リセットは不要（フィルターを狭める方向に変えた直後は、たまたま古いカウンター値が新しい
小さいしきい値を超えていれば次のtickで即座に更新される）。

**ドップラー補正・リグ送信をQtメインスレッドから完全に独立させる
（`DopplerWorker`、2026-07-10 実装）**

地図関連の負荷軽減後も、「ドップラー補正の更新間隔自体をメインスレッドの混雑から独立させたい」
という要望があった。コードを精査した結果、実は**リグへの実際のCAT送信（`set_vfo_frequencies()`）
は既にバックグラウンドスレッド化済み**だった（`_rig_busy_lock`/`_rig2_busy_lock`で「前回の送信が
終わっていなければスキップ」という、FT4のデコードと同じパターンが既に実装されていた）。残っていた
本当の問題は、**「新しいドップラー補正サイクルを開始するトリガー」自体が`_on_tick()`（1秒ごとの
QTimer）でしか発火せず、`_on_tick()`自体が他の処理（世界地図更新など）で不規則になる影響を
引き続き受ける**、という点だった。

**設計**: `src/core/doppler_worker.py`の`DopplerWorker`が、FT4の`Ft4RxCaptureWorker`と同じ
`threading.Thread`＋`time.sleep()`ベースの精密な待機ループで、`MainWindow._doppler_cycle()`を
一定間隔（デフォルト1秒、後述の「Cycle」設定で変更可）ごとに呼び出す。`Ft4RxCaptureWorker`と
異なり音声バッファのような状態は持たず、単に「一定間隔でコールバックを呼ぶだけ」の汎用的な
トリガーとして実装（`set_interval()`で実行中でも間隔変更可能）。

**`MainWindow._doppler_cycle()`**（新設、`DopplerWorker`のスレッドから呼ばれる。Qtメインスレッド
ではない）:
- 衛星観測（`self._engine.observe()`、`SatelliteEngine`はスレッドセーフ設計）・ドップラー計算・
  Tuneオーバーライドの消費・リグ1/2への送信トリガーを、旧`_update_selected_satellite()`から
  ほぼそのまま移動
- **Moon/EME（MOON_ID）は対象外**: `_update_moon()`が引き続き独自に同等のロジックを
  `_on_tick()`から実行する（変更なし）。Moonパスは衛星パスほど時刻精度がシビアでないため、
  2つの経路を統合するリスクを取らない判断（2026-07-10）
- Qtウィジェットには一切触れない。表示に必要な計算結果（`DopplerDisplayUpdate`データクラス:
  dl_nom/dl_corr/dl_shift/ul_nom/ul_corr/ul_shift/mode/ctcss_display）は`_doppler_computed`
  シグナル経由でメインスレッドの`_on_doppler_computed()`に渡す
- リグへの実送信（`_rig_send()`/`_rig2_send()`の`threading.Thread`起動）はそのまま維持。
  `DopplerWorker`自身のループはCAT応答待ちで一切ブロックされない

**Tuneオーバーライドの二重消費防止**: `_tune_dl_override`/`_tune_ul_override`は「一度使ったら
Noneに戻す」一回限りの消費ロジックを持つ。`_doppler_cycle()`が衛星パスの**唯一の**消費者になり
（`_update_moon()`は独立した別の読み取り箇所を持つ）、MOON_IDを除外しているため両者が同時に
動くことはなく、二重消費のレースは発生しない。

**`_update_selected_satellite()`側の変更**: ドップラー計算・リグ送信ブロックを丸ごと削除し、
代わりに`self._latest_doppler`（ワーカーが最後に計算した結果、`_on_doppler_computed()`で
更新）を読むだけにした。Dashboard更新は、トランスポンダー未選択時は位置のみ、選択時は
`self._latest_doppler`があればその周波数情報を使う（まだ1周期も経っていない場合は位置のみに
フォールバック）。`_on_transmitter_changed()`で`self._latest_doppler = None`にリセットし、
前のトランスポンダーの周波数が新しい選択に対して一瞬だけ古いまま表示される事故を防止。

**既存「Cycle」設定の転用**: `rig_cycle_ms`（Rig SettingsのCycleスピンボックス、10〜10000ms）は
従来`self._timer`（表示更新用1秒タイマー）の間隔を変更していたが、`_doppler_worker.set_interval()`
を呼ぶよう変更。`self._timer`自体は今後1秒固定（表示更新はもうタイミングクリティカルではないため
ユーザー調整不要と判断）。

**教訓（過去の議論から）**: CAT通信のラウンドトリップ時間（FTX-1Fで1コマンドあたり約150ms）が
物理的な下限になるため、間隔をむやみに縮める（例: 0.1秒）意味は薄い。今回はあくまで「間隔の
規則性を確保する」ことが目的で、間隔の数値自体はデフォルト1秒のまま変更していない。

テスト: `tests/test_doppler_worker.py`（6件、実際に`threading.Thread`を動かし、精密な間隔での
繰り返し発火・`stop()`後の停止・`start()`の冪等性・`set_interval()`の即時反映・コールバック内
例外がループを止めないこと・負の間隔値のクランプを検証。Qtイベントループ・実リグ不要）。

**一時ログ`TEMP_DOPPLER_RATE_LOG`・`main_window tick duration`は削除済み（2026-08-03）**

RS-44のTCA付近ドップラー変化率とFT4デコード失敗の相関を調べる目的で追加していた
`_doppler_cycle()`内の`TEMP_DOPPLER_RATE_LOG`ログ、および`_on_tick()`内の
`main_window tick duration`ログは、どちらも調査自体は完了していたにもかかわらず
コードから削除し忘れたまま残っていた。GitHub Issue #16のFT4デバッグで、この2つが
`ft4_decode.log`ファイルへ衛星選択の有無に関わらず起動直後から書き込み続けるため、
「FT4デコーダーがアプリ起動時から常駐している」という誤った印象を報告者に与える一因に
なっていたことが判明し、`src/ui/main_window.py`から該当行（および使われなくなった
`get_ft4_decode_logger`インポート）を削除した。

**教訓**: 一時診断ログは「削除すること」という自己指示をコード内・CLAUDE.md内に書き残す
だけでは不十分で、実際に消し忘れたまま長期間残り続けることがある。特に共有ログファイル
（`ft4_decode.log`）に複数の無関係な診断が同居していると、片方の存在が別の調査対象の
挙動を誤解させる副作用を生みうる。

**起動時NTPチェック — OS時計を直接補正せず、内部オフセットでFT4/Q65タイミングだけを
補償する設計（`src/core/clock_offset.py`、2026-07-23 実装）**

`MainWindow._check_ntp_sync_background()`（起動時にバックグラウンドスレッドで1回実行、
`core/ntp_check.py`が自前のSNTPラウンドトリップでOS時計とのズレを測定）は元々ズレを
検出すると警告ダイアログを出すだけだった。Windowsでこのダイアログが頻繁に出るがOS側の
時刻同期はコントロールパネルを開く必要があり面倒、という指摘を受け、**OS時計そのものを
自動修正する方式ではなく、測定したオフセットをアプリ内部でFT4/Q65のタイミング計算にだけ
適用する方式**を採用した。

**OS時計自体を直接補正しなかった理由**: Windowsで実際の時刻を変更するには管理者権限
（`SeSystemtimePrivilege`）が必要で、起動のたびにUAC昇格ダイアログが出るか、昇格なしで
実行されている場合は黙って失敗する。一方、この警告が存在する本来の目的
（`_NTP_DRIFT_WARN_THRESHOLD_S`のコメント参照）はFT4/Q65の6〜60秒周期境界検出の精度
確保であり、OS時計そのものを直す必要はない——**アプリ内部で使う「今の時刻」だけを
補正すれば同じ目的を達成でき、管理者権限もUAC昇格も不要**という判断（ユーザー確認済み）。

**設計**: `core/clock_offset.py`が`set_clock_offset(offset_s)`/`get_clock_offset()`/
`corrected_time()`（`time.time()+offset`）/`corrected_utcnow()`（`datetime.now(UTC)`相当）
を提供するプロセス全体のグローバル状態（`threading.Lock`保護）。起動時のNTPチェックで
`result.reachable`なら**ズレの大小に関わらず常に**`set_clock_offset(offset)`を呼ぶ。
NTPサーバーに一切到達できなかった場合（オフセット自体が測定不能）のみ、従来通りの
モーダル警告ダイアログ（`_ntp_check_failed`）を表示する。ズレを測定・補正できた場合は
モーダルを出さず、`_ntp_offset_applied`（新設シグナル）経由でステータスバーに8秒間だけ
表示する非モーダルな通知に変更した（補正済みなのでFT4/Q65のデコードには実害がなく、
ユーザーの操作を止める必要がないため）。

**タイミングクリティカルな箇所を`corrected_time()`/`corrected_utcnow()`に置き換え済み**:
- `comms/ft4/scheduler.py`（`Ft4Scheduler.current_slot_info()`・`_tick()`）
- `comms/ft4/rx_capture.py`（`Ft4RxCaptureWorker._run()`—境界計算に使う`time.time()`は
  スリープ時間の算出にも使われるため、一部だけ補正すると基準がずれて逆にタイミングが
  狂う。同一関数内の`time.time()`は例外なく全て`corrected_time()`に統一した）
- `comms/q65/scheduler.py`（`Q65Scheduler`の`utc_now()`/`period_phase()`/`period_index()`/
  `rx_start_time()`）
- `ui/q65_tab.py`（`_check_period_boundary()`の`now`。`self._scheduler.period_phase()`が
  既に補正済み時刻を使うため、比較対象の`now`だけ生の`time.time()`のままだと基準がずれる）

**意図的に対象外にしたもの**: `comms/ft4/qso.py`・`comms/q65/qso.py`の`datetime.now(UTC)`
（QSOログのタイムスタンプ記録用）・`ui/ft4_tab.py`の表示用UTC時計ラベルは、周期境界検出の
精度には関係しないため今回は変更していない（将来ログの正確性を上げたい場合は追加検討）。

テスト: 既存の`tests/test_ft4_rx_capture.py`（実スレッドを動かすテスト）で回帰がないことを
確認済み。`core/clock_offset.py`自体に専用テストは無い（`time.time()+定数`という自明な
関数のため、既存テストの実行結果が変わらないことをもって十分と判断）。

### コミュニティ周波数（src/data/community_transmitters.json）

| 衛星 | Rx (DL) | Tx (UL) | Mode（DB `mode`列） | invert | 出典 |
|------|---------|---------|------|------|------|
| RS-44 (NORAD 44909) | 435.612 MHz | 145.993 MHz（09-30に145.9906へ変更→10-01に145.993へ戻し、代わりにUL Offset −2400Hzで運用） | USB-D（invert=true→UL側はLSB-D） | true | JH1NHK→Rymansat Satellite Tracker |
| JO-97 (NORAD 43803) | 145.857 MHz | 435.118 MHz（2026-12-29にUL Offset −1900Hzを既定追加→実効435.1161。Rymansat値に合わせた。実QSOでは未確認） | USB-D（invert=true→UL側はLSB-D） | **true**（2026-08-02修正） | JH1NHK |
| MO-122 (NORAD 60209) | 435.812 MHz | 145.938 MHz | USB-D | false | JH1NHK |
| REPLICATOR-2 (NORAD 69927) `community-replicator2-ax25-tlm` | 400.500 MHz | — | GMSK（baud 9600） | false | SV2HWM（GetKISS の AX.25 UI フレーム） |
| REPLICATOR-2 (NORAD 69927) `community-replicator2-fm-music` | 400.500 MHz | — | FM | false | 2026-10-16 録音の解析・SV2HWM |
| OTP-2 (NORAD 63235) `community-otp2-fm-music` | 400.500 MHz | — | FM | false | ユーザー報告（2026-10-15） |
| T.MicroSat-1 (NORAD 66766) `community-tmicrosat1-fm-music` | 401.025 MHz | — | FM | false | 2026-10-14 録音の解析・ユーザー報告 |
| OPTISAT (NORAD 68418) `community-optisat-fm-music` | 400.360 MHz | — | FM | false | ユーザー報告（2026-10-15）。搬送波の位置は未計測 |

**REPLICATOR-2（2026-10-16 追加）**: SATNOGS には「Mode U - Transmitter」（GFSK 9600）1 件しかなく、
フレーミングが分からないため 2 件を追加した。`AX.25 9K6 TLM` は description の "AX.25" と baud 9600 で
`is_ax25_telemetry_transmitter()` に一致し Telemetry タブの AX.25 モードに出る（**FBSAT59 自身での
デコードは未確認**。SV2HWM の動画に映った GetKISS の KISS フレームが根拠）。`FM Music` は約 4.8 kHz
離れた 2 周波 FSK を矩形波の音程で切り替えるメロディで、**狭帯域 FM 復調（±9 kHz IF）だけで
そのまま聞こえる**（デジタルプロトコルなし、約 180 秒周期。ドップラー補正済みの IQ 録音で確認）。
**FM Music の水平展開（2026-10-16）**: AMSAT Status で Music と書かれた衛星は概ね FM でメロディを
流していることがユーザーの確認で分かり、SATNOGS に FM のエントリがない OTP-2・T.MicroSat-1・OPTISAT
にも同じ `FM Music — community` を追加した。周波数は各衛星の AX.25 テレメトリ（GFSK）と同じ（メロディ
はテレメトリと同じ送信機で、T.MicroSat-1 の録音でもバーストと同じ帯域に出ていた。音程は 391〜586 Hz の
階段状）。OPTISAT は SATNOGS に別の FM「Telemetry」行（400.356 MHz）があるが、メロディかは未確認。
コミュニティ衛星は 7→8 件（REPLICATOR-2）→11 件（上記 3 衛星）になり、`tests/test_main_window.py` の
件数アサーション 3 箇所を都度更新した（CI で確認すること）。

`description` は引き続き「FT4 Calling — community standard」のまま（FT4タブの自動オープン判定は
description文字列を見るため無関係）。`mode` 列だけ実際のリグCATモードを表す `USB-D`/`LSB-D` に
変更している。詳細は後述の「モード文字列 → リグCATモード変換テーブル」参照。

**JO-97 の invert 誤り修正（2026-08-02、GitHub Issue #16、v0.2.48）**: 当初 `invert: false`
として登録していたが、報告者からIC-9700実機でSub側の側波帯（USB/LSB）が期待と逆になる
という指摘があり、SATNOGS自身の公式データ（`db.satnogs.org`のJO-97トランスミッタAPI応答、
"U/V SSB Transponder" エントリで `downlink_mode=USB`・`uplink_mode=LSB`）を確認したところ、
反転トランスポンダーであることが確定した。`invert: true` に修正し、descriptionも
「(U/V transponder)」から「(U/V inverting transponder)」に変更。RS-44と同じ反転パターン
（DL=USB-D固定・UL側は`_MODE_INVERT`のUSB-D⇔LSB-D変換で自動的にLSB-Dになる）に統一された。

**RS-44 のアップリンク周波数を145.993→145.9906に変更（2026-09-30。2026-10-01にカタログ値は145.993へ戻し、UL Offset −2400Hzで同じ実効周波数にする方式へ変更。[docs/doppler-tuning.md](doppler-tuning.md)参照）**: 実パス試験（09-30、
[docs/hamlib.md](hamlib.md)参照）でQSOが一件も成立せず、ユーザーからモード（USB/LSB）の
疑いが提起された。調査の結果モード自体（UL=LSB-D）はSATNOGS公式APIの`uplink_mode: LSB`
（`db.satnogs.org/api/transmitters/?satellite__norad_cat_id=44909`で直接確認）と一致しており
問題なしと判明したが、多くのJA局が実際に使っているRymansat Satellite Tracker
（github.com/RymansatSatelliteTracker/RST、`satellite_data/frequency.json`のRS-44
`uplink3`）はUL=145.9906MHzを使用していることが判明。そのPR #182の添付表（出典不明の
外部提供表）を遡ると、SSB・CW・Digitalの各行でUL+DL合計がSATNOGSのパスバンド境界から
導いた理論定数（581.605MHz）と2〜7kHz程度ズレており、単一の数式から厳密に導出された値
ではなく実運用report寄せ集めの値と見られる。この程度のズレはFT4デコーダーの探索帯域
（通常±1kHz以上）や、6年選手の衛星発振器ドリフトを考えれば実害は薄いと考えられるが、
「実際に多くの局が使っている値に合わせる」方が相手に聞こえる可能性を上げるという
ユーザー判断で、コミュニティ標準のUL値をRymansat Trackerに合わせて変更した。DL側
（435.612MHz）は両者で完全一致しており変更なし。

#### 地上系 APRS プリセット（2026-10-07）

APRS を衛星ではなく地上（ハンディ機 ⇔ 自局の FT-991 など）で送受信確認するための、疑似衛星
**「Terrestrial 1200 / 9600 (地上系)」**（NORAD ID **-2 / -3** = `core.engine.TERRESTRIAL_IDS`。Moon の -1 と同じ負数センチネル）。
**周波数ごとに別の疑似衛星にしてある**: Quick Panel の Input Source は衛星単位で 1 項目しか出さず、最初に一致した
トランスポンダーを選ぶため、1 衛星に 2 件だと 9600 が選べなかった（初版の不具合、同日修正）。タブの Baud コンボを
手で変えても周波数は変わらない（baud→周波数の連動はしない）ので、周波数を変えるときは Input Source を切り替える。
`community_transmitters.json` に 2 件:

| uuid | 周波数（UL=DL のシンプレックス） | baud | mode |
|---|---|---|---|
| `community-terrestrial-aprs-1200`（-2） | 144.660 MHz | 1200 | `FM-D` |
| `community-terrestrial-aprs-9600`（-3） | 144.640 MHz | 9600 | `FM-D` |

- description に "APRS" を含むので APRS タブの Quick Panel Input Source に出て、baud 列から Auto が 1200/9600 を選ぶ。
- **ドップラーなし**: TLE を持たないので、`SatelliteEngine.observe(-2)` は距離変化 0 の固定観測値（EL 0°/AZ 0°、
  `is_above_horizon=True`）を返す。ドップラー系の経路（`_doppler_cycle`・`_ul_corr_at`・`_dl_corr_at` 等）は
  `observe()` が None だと周波数を一切設定せず戻るため、この固定値で既存経路をそのまま通している（補正量は 0 Hz）。
- **新モード `FM-D`（DATA-FM）**: FT-991 CAT `MD0A;`、Hamlib/rigctld は PKTFM、Icom は FM(0x05)+DATA フラグ。
  FTX-1 のコード表には未追加（DATA-FM のコードが未確認のため。未登録モードの既定動作に落ちる）。
  Edit Transmitter ダイアログのモード選択にも追加。
- 古い衛星チェック `fetch_legacy_tles()`（旧 `norad_cat_id < 10000`）は負の ID を巻き込むため
  `BETWEEN 1 AND 9999` に変更（これがないと -2 が「TLE なし→非表示」にされる）。他の TLE 自動処理は
  10000〜89999 / 90000 以上の範囲指定なので -2 は対象外。
- **Quick Panel の負 ID 判定（同日修正）**: Input Source の「Others」は値 -1（`SatDetailPanel.INPUT_SOURCE_OTHERS`）。
  `_on_comms_satellite_requested` / `_restore_comms_satellite` が「負の値は全部 Others」と判定していたため、-2/-3 を選んでも
  何も起きず周波数が出なかった。判定を -1 だけに限定した。**新しい負数センチネルを足すときはこの 2 箇所に注意**。
- **スプリットを使わず VFO-A 単一で運用（同日修正）**: 初版は UL=DL のスプリットで登録したが、FT-991A + rigctld（NET）では
  スプリット TX 周波数の書き込み（`I`）が `Protocol error (-8)`（`'FT3;' != 'A144660000;'` のような応答ずれ）で多数失敗し、
  成功扱いでも 0 ms で通信していない例があった（rigctld.log の直近で失敗 196 件・成功 19 件）。接続時の周波数プリセットは
  応答を見ていないので失敗に気づけず、**TX が VFO-B の古い周波数のまま出て**、ハンディ機では「キャリアは出るが何も聞こえない」
  になった（手動 PTT のテストトーンも同様）。対策として `HamlibNetController.set_simplex(True)`（`MainWindow` が
  `norad_cat_id ∈ TERRESTRIAL_IDS` のときに設定）で、接続時・プリセット時に `S 0 VFOA`（スプリット OFF）、周波数は
  `F`（DL）のみ・`I` は送らない、モードは VFO-A 単一（FT-991 は SV 往復で両 VFO）にした。衛星の動作は変えていない。
  Direct 接続は未対応。
- **実機で変調が乗らなかった最終原因は FT-991A のメニュー 079（FM PKT MODE）が 9600 だったこと（2026-10-08）**。
  アプリ側の不具合ではなかった。切り分けの経緯と教訓: ①TX が別周波数（スプリット）→ 上記のシンプレックス化で解消、
  ②USB の切断・再認識後の PortAudio/PTT 古いハンドル → 自動復帰を追加、③最後に 079 を 1200 にして解決。
  その間に誤った推測（メニュー 074/077/076、電波の回り込み）を挟んだので、**ログ・読み出しなど事実で確認してから**
  原因を断定すること。無線機の送信が「キャリアのみ」のときは、周波数（スプリット）とメニュー 079 を最初に確認する。
- **既知の限界**: 衛星リストには TLE なしの行として並ぶ。ローテーターはこの疑似衛星では使わない前提（AZ0/EL0 を返す）。
  GUI 上の表示・DATA-FM の実機動作は未確認。

#### USB 音声デバイス・PTT シリアルの再認識からの自動復帰（2026-10-08）

FT-991A の USB（CP2105 のシリアル 2 本＋USB Audio CODEC）は、数分おきに丸ごと切断・再認識されることがある
（原因は未特定。メニューや電波の回り込みとは無関係。macOS の `log show` で
`AppleUSBHostPort::terminateDevice: destroying 0x10c4/ea70` が出る）。そのときアプリは起動時の状態のまま残り、
送信が静かに失敗していた:

- **PortAudio は起動時に一度だけデバイス一覧を作る**。再認識後も名前・番号は同じに見えるが、内部の識別が無効になり、
  出力を開くと `Internal PortAudio error [PaErrorCode -9986]`、入力は無音（RX レベル -120 dBFS）になる。新しく起動した
  プロセスは開ける（実験で確認: 長寿命プロセス FAIL / 新規プロセス OK、`device 0` の名前表示は変わらない）。
  Rig Settings の「デバイスを更新」も `query_devices()` が同じキャッシュを返すだけで、何も更新していなかった。
- **PTT シリアル（NET モードの DTR/RTS）** は接続時に開いたままなので、再認識後は `[Errno 6] Device not configured`
  で PTT が入らない。

対策:
- `AudioDeviceManager.reinitialize_portaudio()` — 共有入力ストリームを閉じて購読者を保ったまま `sd._terminate()` →
  `sd._initialize()` でデバイス一覧を作り直し、入力を開き直す。**PortAudio を終了すると、このクラスの管理外の
  ストリーム（SDR の音声出力など）も閉じる**（SDR 出力は次のブロックで自分で開き直す）。壊れているデバイスにだけ使う。
- `AudioDeviceManager.ensure_output_ready(device, rate)` — 無音の出力ストリームを開いて閉じ、失敗したら上記を 1 回行って
  再試行（2 回目も失敗なら例外）。`PttAudioTxWorker`（APRS・ARICA-2）は **PTT を入れる前** にこれを呼ぶ（回復中に無変調
  キャリアを出さないため）。
- `HamlibNetController.set_ptt(True)` — RTS/DTR 線を入れられなかったら、ポートを開き直して 1 回だけ再試行。
- Rig Settings > Sound Card: 「Refresh Devices」は先に PortAudio を作り直す。「Test」は出力を開けなければ同様に回復。
- 未対応（同じ `sd.play()` を直接呼ぶ）: FT4・Q65・AX100 の送信。必要になれば `ensure_output_ready()` を前置きする。
- 受信は、送信時の回復か「Refresh Devices」の押下で復帰する（常時監視はしていない）。
- 送信ごとのログ（`TX[APRS]: start / PTT on / audio playback started / playback finished`）を `fbsat59.log` に出す。

### Comms Quick Panel 設計（src/comms/mode_detection.py, src/ui/main_window.py — 2026-07-04 実装）

#### 概要

Communicationsタブ（FT4・APRS・SSTV/SSDV・CW Decoder・Q65・METEOR・Telemetry）を開いている間、
右側の「Satellite Detail」パネル下部に「Quick Comms Control」枠を表示する。Rig接続や周波数確認、
衛星位置確認のために Radio Control / Dashboard タブへ行き来する手間を減らすための機能。

表示要素（すべて `SatDetailPanel` クラス内、main_window.py）:
- ミニレーダー（`RadarView(compact=True)` — 凡例・ステータス文字列を省略し円を最大化。NSWEラベルは6pt）
- Input Source コンボ（衛星クイック選択。タブごとに対象衛星を動的フィルタ）
- D:/U: 周波数（Radio Control のドップラー補正値、または METEOR は SatDump 固定周波数をミラー）
- Rig 1 / Rig 2 / Rotator 接続プロキシボタン（`RadioControlWidget` の実ボタンを `.click()` するだけで、
  接続ロジック自体は一切重複させない）

Dashboard 等の常駐タブに切り替えると自動的に非表示になる（後述のスプリッター復元とセット）。

#### mode_detection.py — タブ別設定の単一情報源

`src/comms/mode_detection.py` の `COMMS_TAB_CONFIG` に、各タブの Quick Panel 表示設定を集約する:

| タブ | Input Source | 周波数欄 | 理由 |
|---|---|---|---|
| FT4 / APRS / SSTV | ○（動的フィルタ） | Radio Control ミラー | 対象衛星が少数〜中程度で絞り込みが機能する |
| CW Decoder | × | Radio Control ミラー | CW対応衛星が多すぎて絞り込みの意味がない |
| Q65 | × | 非表示 | 固定EMEバンド運用でトランスポンダー選択と無関係 |
| METEOR | × | SatDump固定周波数 | 独自の Pipeline コンボが既にあり、周波数もRadio Controlとは無関係（固定） |
| Telemetry | × | Radio Control ミラー | 独自の専用衛星コンボ（AFSK/gr-satellites）が既にある |

`is_ft4_transmitter()` / `is_aprs_transmitter()` / `is_sstv_transmitter()` / `is_cw_transmitter()` は
`RadioControlWidget._check_comms_auto_open()`（トランスポンダー選択時の自動タブオープン判定）と
**共有**しており、判定基準がQuick Panelの対象衛星リストと自動オープン判定とでズレることを防ぐ。

`is_ft4_transmitter()` は `"FT4"` のみに一致し、`"FT8"` には一致しない（2026-07-04 修正）。
FT4（6秒周期）とFT8（15秒周期）はプロトコルが異なり、アプリのFT4タブは6秒周期専用のため、
"FT8" とだけ書かれたトランスポンダー（例: Ariane 6 上段の GENESIS-A ペイロード）を拾うと、
実際には絶対に復号できないタブが開いてしまう。

**`is_aprs_transmitter()` の判定基準（2026-09-06 変更、C2 ルール）**:
`"APRS" in desc` **または** `("DIGIPEATER" in desc かつ mode == "AFSK")`。
以前は `"APRS" in desc or mode == "AFSK"` で、**mode=AFSK 単独で一致**していた。
これだと KOSEN-2R「Mode U - AFSK1k2 - AX.25」のような **AFSK1k2 の AX.25
テレメトリービーコン**（本来 Telemetry タブの担当）まで APRS 扱いになり、
(a) そのトランスポンダーを選ぶと Rig 1 接続時に APRS タブが自動オープンする
（`_check_comms_auto_open` が `_pending_comms_tab="aprs"` をラッチ →
`_finish_rig1_connect` が `aprs_transponder_selected` を emit）、
(b) APRS の Quick Panel 衛星フィルタに AFSK テレメトリー衛星が数十件並ぶ、
という2つの実害があった（実機報告 2026-09-06）。`mode=="AFSK"` 単独を落とし、
"DIGIPEATER" 表記かつ AFSK のものだけ追加で拾うことで、"APRS" 表記の無い実在の
AFSK1k2 パケットデジピーター（CSS Tianhe / KOYO / SCION-X / UiTMSAT-2 / PARUS-T1、
いずれも mode=AFSK）は維持しつつ、Direwolf で復調できない GMSK / FSK-AX.100
デジピーター（MARMOTSat・BEESAT 等）と AX.25 テレメトリー機は除外する。
Telemetry タブのマッチャー `is_ax25_telemetry_transmitter()` は従来どおり
mode=AFSK 単独で全 AFSK1k2 機を拾う（こちらはそれが正しい）。

`get_norads_for_tab(conn, tab_key)` は `matcher` を使い、`transmitters` テーブルを
`satellites.is_hidden = 0` で JOIN した上で対象衛星の NORAD 一覧を返す。この JOIN がないと、
TLE自動クリーンアップや仮ID移行で `is_hidden=2` になった衛星の残存トランスミッタ行が
Input Source コンボに混入する（2026-07-04、CAS-11 で発覚・修正済み）。

#### SSTV タブの Input Source 帯域分割（2026-10-03）

`COMMS_TAB_CONFIG["sstv"].split_by_band=True`。SSTV に一致するトランスミッターが VHF（144–148 MHz）と
UHF（420–450 MHz）の両方にある衛星（ISS）は、Input Source が `ISS (V)` / `ISS (U)` の 2 項目になる
（それまでは常に先頭一致の Mode V のみ。2026-10-03 の ISS SSTV は Mode U だった）。コンボの値は int のまま、
U 項目は `norad + BAND_U_OFFSET(10_000_000)`（`band_input_value()`/`split_input_value()`）。素の NORAD は
V/分割なしを意味するので、旧形式の保存設定もそのまま読める。`ISS (U)` は説明に "Robot" を含むもの
（437.550 MHz）を優先（`pick_transponder_for_band()`）。他タブは分割しない。

#### 通信タブを開いたときの入力元の再適用（2026-10-09 修正）

通信タブ（Input Source コンボ付き）を表示するたびに、前回そのタブで選んだ衛星を再適用する
`MainWindow._restore_comms_satellite()` があった。2026-10-09、JAMX01 の IQ 録音中（Autotrack）に SSTV/SSDV タブを
開いたところ、保存されていた `"sstv": 61781`（ASRTU-1）へ**パスの途中で切り替わり**、ドップラー補正の対象が
変わった（ログ上は「ASRTU-1 の既定トランスポンダー→『Mode U - SSDV』」が 2 回。同じ操作の 2 回目も同様）。
修正: (1) 現在選択中の衛星がそのタブの Input Source に載っているなら再適用しない（パネルの初期表示も、
現在の衛星を保存値より優先。同じ衛星の「ISS (U)」のような保存済み帯域項目は維持）。(2) Autotrack が追尾中
（`_autotrack_enabled` かつ `_autotrack_tracking_norad` あり）は再適用しない。現在の衛星がタブの対象外で
追尾中でもない場合は従来どおり保存値を適用。

#### 衛星選択フロー（`MainWindow._on_comms_satellite_requested`）

Telemetryタブの `_on_telemetry_satellite_requested()` と同型の汎用ハンドラ:
1. 衛星フィルターを「All Satellites」に切り替え
2. `_select_satellite_by_norad(norad)` で左リストを選択
3. `_refresh_radio_control(norad)` でトランスポンダー一覧を取得
4. `COMMS_TAB_CONFIG[tab_key].matcher` に最初に一致するトランスポンダーを自動選択

#### スプリッター自動縮小・復元（`MainWindow._on_tab_changed`）

`_resident_tab_widgets`（Dashboard/World Map/Radar/Pass Chart/Group Pass Chart/Radio Control/
SDR Control）に含まれないタブ（＝Communicationsタブ全般）、および resident だが例外的に
**SDR Control**（2026-09-28 以降。`MainWindow._hides_pass_panel()`）がアクティブになったとき:
- 直前のスプリッターサイズを `_pass_panel_saved_sizes` に退避（すでに退避済みなら上書きしない。
  Comms タブ同士を連続で切り替えても元のサイズを覚え続ける）
- 下部 Upcoming Passes パネルを `PassPanel.minimumHeight()`（200px）まで縮小し、
  Decoded Messages 等の表示領域を最大化
- resident タブに戻ったら退避したサイズへ復元し、Quick Comms Panel を非表示化

`MainWindow._comms_tab_keys: dict[QWidget, str]` が各 Communications タブのウィジェットと
`COMMS_TAB_CONFIG` のキー（`"ft4"` 等）を対応付ける。各 `_on_open_*()` でタブ生成直後に登録する。

METEOR タブは `MeteorTab.current_rx_frequency_mhz()` を通じて選択中のパイプライン
（`METEOR_PIPELINES`）の固定周波数を返す。SatDump は Radio Control の選択と無関係に
この固定周波数で受信するため、D:欄はここから取得し、U:欄は常に「RX only」表示にする。

#### `SatDetailPanel.refresh_freq_mirror()` の可視性判定に関する注意

Quick Panel が表示中かどうかの判定には `self._active_comms_tab is not None` を使う。
`QWidget.isVisible()` は、そのウィジェットの属するトップレベルウィンドウが実際に `show()` されて
初めて `True` を返す仕様のため（オフスクリーンテスト等でウィンドウを show していないと常に
`False` になる）、内部状態フラグの方を判定に使うこと。

#### 関連する副次修正（Quick Panel 実装中に発覚・2026-07-04 修正）

- **衛星名プレースホルダーバグ**（`TransmitterManager.sync_from_satnogs()`）: トランスポンダー
  同期が先に衛星レコードを仮登録する際、トランスミッタの `description`（例: "Mode U - CW"）を
  そのまま衛星名として使っていたため、後から正しい名前が判明しても永遠に上書きされない衛星が
  発生していた（`satnogs_source_id` を持つ衛星10件で発覚）。プレースホルダー判定を
  `_is_placeholder_name()` に共通化し、フォールバック名を `#{norad}` 形式に統一。既存の壊れた
  データは `database.py` の `_apply_migrations()` に追加した自己修復クエリ（仮ID側の正しい
  名前をコピー・冪等）で次回起動時に自動修復される
- **Open in SatNOGS のネットワークエラー切り分け**（`MainWindow._fetch_satnogs_uuid_bg`）:
  従来は接続エラー・タイムアウトも「SatNOGS page not found」に丸められ、実際の原因（回線側の
  問題か本当に存在しないのか）が画面から判断できなかった。`httpx.HTTPError` を個別にキャッチし
  `_satnogs_network_error` シグナルで別メッセージを表示するよう分離

## Communications 機能設計方針（2026-06-12 確定・v0.2.0 基本実装済み）

### 概要

メニューバーに **Communications** メニューを新設し（Radio と Autotrack/Record の間）、
APRS・FT4・SSTV 等のデジタル通信機能をサブメニューとして追加していく。
各機能は専用タブとして開き、× ボタンで個別にクローズできる非常駐タブとして実装する。

**メニュー構成:**
```
File / Satellite / Radio / Communications / Autotrack/Record / View / Help
                              └── APRS        （v0.2.0 実装済み）
                              └── Telemetry   （v0.2.0 実装済み）
                              └── SSTV / SSDV （feature/communications 実装済み）
                              └── FT4         （feature/communications 実装済み）
```

---

### SSTV / SSDV 機能設計（feature/communications 実装済み）

#### 概要

SSTV（アナログ画像伝送）と SSDV（デジタル画像伝送）をひとつの **SSTV タブ**で受信・表示する。
音声入力（リグサウンドカード / SDR）を共通インターフェースとし、デコーダーをモードで切り替える。

#### 受信経路と対応モード

| モード | 伝送方式 | 入力 | デコーダー | 代表衛星 |
|---|---|---|---|---|
| SSTV | FM 音声変調（アナログ） | sounddevice（44.1 kHz）/ SDR 音声出力（48 kHz） | **自前デコーダー**（`comms/sstv/decoder.py`、numpy/scipy。pySSTV は使っていない） | ISS（Robot36/PD120）・IO-86 等 |
| SSDV（音声経路） | FM 音声変調（デジタルパケット） | sounddevice / SDR 音声出力 | `ssdv` CLI ツール（サブプロセス） | 一部 CubeSat |
| SSDV（AX.25経路） | AX.25 パケット | SSDV タブが自分で AX.25 受信を開始（SDR / Rig+サウンドカード）。**HEX 貼り付けでも可** | `ssdv` CLI ツール | JY1Sat 等（将来） |

#### ディレクトリ構成

```
src/
├── comms/
│   ├── sstv/
│   │   ├── __init__.py
│   │   ├── decoder.py      # SstvDecoder — 自前のストリーミングデコーダー（Robot36/PD120）
│   │   ├── file_decoder.py # load_audio_mono() — 録音ファイル(MP3/WAV)→44100Hzモノラルへ変換（後述）
│   │   └── ssdv.py         # SsdvDecoder — ssdv CLI サブプロセス管理・パケット再構成
```

#### 自動タブオープン（Radio Control 連動）

トランスポンダー選択時に description / mode を検査し、対応タブを自動オープンする。

```python
desc = xpdr.description.upper()
if "SSTV" in desc or "SSDV" in desc:
    → SSTV タブを自動オープン
if "APRS" in desc or xpdr.mode == "AFSK":
    → APRS タブを自動オープン
```

- Communications メニューからの手動オープンも引き続き可能（機能の存在をユーザーに示す）
- 既に開いている場合は重複して開かない（フォーカスを移動するだけ）

#### 録音ファイルからの画像デコード（2026-07-24 実装、`📂 Decode Recording…`）

Radio Control の音声REC機能（2026-09-28 に SDR Control 側の音声 REC は削除。従来は共に `~/audio_recordings` にMP3保存）で録れた
音声から、ライブ受信を待たずにSSTV画像を再生成できる。**SSTVモード専用**（SSDVはAX.25パケット
経由でデコードする設計のため、音声ファイル再生では対応不可）。

- **MP3→PCM変換**: `soundfile`（libsndfile 1.1+同梱、`pip install soundfile`のみでffmpeg等の
  外部ツール不要）を新規依存として追加（`pyproject.toml` の `packaging`/`sdr` extras）。
  `file_decoder.load_audio_mono(path, target_rate)` がファイルを読み込み・モノラル化・
  44100Hzへリサンプル（`scipy.signal.resample_poly`、AudioDeviceManagerの`_resample()`と
  同じアンチエイリアシング手法を独立実装——モジュール間の密結合を避けるため意図的に別実装）
- **実際の音声再生はしない**（無音・高速デコード）。ファイル全体を`SstvDecoder.push_samples()`に
  **一度だけ**渡す。ライブ経路のように数秒ごとのチャンクに分けて渡すと、`SstvDecoder._process()`
  が呼び出しのたびに新しい`image`配列・`line=0`から再スタートする実装のため、録音全体を
  横断する1つの同期列を追えず画像が壊れる。ファイル全体が最初から揃っているオフライン処理
  だからこそ、この一括投入が可能かつ最も正確
  （2026-09-24 のデコーダー作り直しで、**1 つの録音に複数の SSTV 送信があっても順に全て**デコードできる。
  録音が画像の途中で終わっていても、`stop()` が届いた分を画像として出す）
- バックグラウンド`QThread`（`_FileDecodeWorker`、src/ui/sstv_tab.py）で実行し、UIをブロックしない。
  デコーダー自体はUIスレッドで生成（信号がQtの自動キュー接続で安全にメインスレッドへ届くため）
- 結果はライブ受信と同じ受信履歴サムネイル一覧・`sstv_log` DB・自動保存PNGに統合。ただし
  ラベル・ファイル名は`self._sat_name`（現在選択中の衛星）ではなく**録音ファイル名（拡張子なし）**
  を使う——録音時に選択されていた衛星と現在の選択が異なる場合の誤帰属を防ぐため
  （`_record_completed_image(qimg, mode, sat_name_override=...)`に共通化）

#### SSDV の受信・「生パケット」/「画像」サブタブ（2026-09-24 実装）

**それまで**: SSDV モードは他のタブが起こした AX.25 受信の生フレームを覗き見るだけで、APRS タブが
開いていないと「先に APRS タブを開いてください」と出た（`MainWindow` が APRS タブの `engine` を
探して渡す作りだった）。しかも判定が「フレームの先頭が `55 66`」だったため、AX.25 ヘッダ付きの実際の
フレームは**一度も一致しなかった**。

**今**:

- **自分で受信を開始**: SSDV モードにすると `AprsEngine`（シングルトン）を owner `"sstv"` で
  起動する（SDR → `start_sdr_direwolf(..., satellite=True)`、Rig+サウンドカード → `start_rig`、
  ボーは `resolve_ax25_modem`）。入力の接続・切断、トランスポンダー変更（ボー変更）にも追従する
  （Telemetry タブと同じ方式）。入力が無くても HEX 貼り付けは使える。`MainWindow` の APRS タブ探索は削除。
- **画像表示区域が 2 つのサブタブ**: 「生パケット」（`_RawPacketEdit`）と「画像」。SSTV モードは画像、
  SSDV モードは生パケットを自動選択。
- **生パケット**: 受信フレームを **1 行 1 フレームの HEX**（`94 A6 62 …`、Telemetry タブ・SatNOGS と同形式）で
  リアルタイム追記（最大 5000 行）。カウンタは「フレーム数 / SSDVパケット数」。
- **貼り付けで画像生成**: テキスト欄にテレメトリータブの HEX や SatNOGS Network の「Data」タブの HEX を
  貼ると、**欄の全文**を解析して画像を作り、「画像」タブへ切り替える（「HEXから画像を生成」ボタンでも同じ。
  「パケットを消去」で全消去）。貼り付けは必ず**独立した行**として入る（カーソル行にくっつけない。
  最初の実装は貼り付け位置の行に連結して壊れた）。`extract_hex_frames()` は、HEX バイトだけの行を
  フレームとみなし、`94 A6`・`94a6`・`0x94,0xA6`・`94:A6` を受け付け、表のコピー（タブ区切り）は最後の
  セルを使い、SatNOGS のタイトル行（`data_obs/2026/9/23/...`）や空行、時刻などは無視する。
- **SSDV パケットの検出**（`find_ssdv_packet()`）: フレーム中の任意の位置の `55 66`（FEC あり）/ `55 67`
  （FEC なし）から末尾（最大 256 バイト）までを候補とし、**CRC-32 が合うものを採用**（AX.25 ヘッダや
  KISS バイトが前にあってよい）。CRC が合わなくても 256 バイトの `55 66` は `ssdv` の Reed-Solomon 訂正に
  任せて渡す。`ssdv -l` の**短いパケット長**（21〜256 バイト）にも対応し、最頻の長さで `-l` を指定する。
- **`SsdvDecoder`**: 画像 ID ごとに整理し、重複を除き、パケット ID 順に並べ、**最もパケットの多い画像**を
  `ssdv -d` に渡す。受信中は 700 ms ごと（バースト単位）に再デコードして画像が育っていく。
  **途中経過は履歴に入れない**（履歴・DB・自動保存 PNG に入るのは、貼り付けからの生成完了時、SSDV モードを
  離れる/タブを閉じるとき）。

**`ssdv` 実行ファイルは最初からアプリに同梱する（2026-09-24）**: それまで `ssdv` は**どこにも同梱・配布
されておらず、SSDV タブは画像を復元できなかった**（`Help > SSDV Installation…` はドキュメントの計画だけで
未実装、Homebrew に formula は無い）。今は Direwolf 等と同じ方式で同梱する:

- `.github/workflows/build-ssdv.yml`: https://github.com/fsphil/ssdv（GPL-3.0、依存ゼロの C、上流は 2025-12 に
  アーカイブ済みなのでコミット `d1ceda8…` に固定）を Linux(x86_64) / macOS(arm64) / Windows(x86_64, MinGW の
  静的リンク) でビルドし、`scripts/ssdv_smoke_test.sh`（JPEG→`ssdv -e`→`ssdv -d`→JPEG を通常/`-n`/`-l 100` で確認）に
  通してから `ssdv-bundle` リリースへ公開する（手動実行、またはこのファイルを main に push すると自動実行）。
- `ci.yml` の 3 つのビルドで `ssdv-bundle` をダウンロード→`ssdv-bundle/`→`fbsat59.spec` が PyInstaller の
  ルート（`_MEIPASS/ssdv[.exe]`）に同梱。ライセンス本文と入手先は `licenses/ssdv/`（COPYING・SOURCE.txt）。
  **リリースがまだ無くてもビルドは通る**（警告を出し、その版の SSDV タブは復元できない）。
- `find_ssdv()` の探索順: ユーザー導入版（`user_data_dir("fbsat59")/ssdv/`）→ PATH → 同梱版。ソースから実行する
  Windows は `scripts/bootstrap_natives.py`（`ssdv` コンポーネント）が同じリリースから取得する。macOS/Linux の
  ソース実行は、ビルドした `ssdv` を `~/Library/Application Support/fbsat59/ssdv/` 等に置く。
- **`ssdv` は別プログラムとして呼び出す**（GPL-3.0 をアプリ（GPL-2.0）にリンク・移植しない）。**Python 移植は
  派生物になるため不可**。呼び出しは**標準入出力ではなくファイル経由**（`main.c` は標準入出力をバイナリ
  モードにしておらず、Windows でパケットが壊れるため。以前の `-` 入力は Windows で動かなかったはず）。

**検証**: 実際の `ssdv -e`（通常/FEC なし/`-l 100`/`-n -l 64`）でエンコードしたパケットを AX.25 ヘッダ付きの
HEX にして貼り付け→全パケット検出→`ssdv -d` で元サイズの画像を復元できることを確認
（`tests/test_ssdv.py`、`ssdv` が無い環境ではその 4 件は skip）。UI は `tests/test_sstv_tab.py`。
**OrigamiSat-2 のフレームには SSDV パケットが見つからなかった**（`55 66`/`55 67` 無し。約 50 バイトの
別形式）。ARICA-2 の 100 バイトフレームも標準の SSDV ではなさそう。標準外の形式は未対応。

#### SSDV (GEOSCAN 9k6) モード — Lobachevsky（2026-10-19 実装・SSDV の実受信は未確認）

SSDV タブの Mode の 5 番目。Lobachevsky（NORAD 67284、Geoscan 16U）専用。以前は DB の送信機名「Mode U - SSDV」に
"SSDV" が含まれるだけで「SSDV (AX.25)」に入っていたが、**この衛星は AX.25 ではない**（9k6 GFSK、Geoscan 独自の
CC1125 フレーミング＝同期語 `0x930B51DE`・PN9・CC11xx CRC16、1 フレーム 74 バイト）。AX.25 モード（Direwolf）では
フレームが 1 つも出なかった。

- **デコーダーは Telemetry タブの gr-satellites モードと同じ**: 同梱の `src/data/gr_satellites_extra/Lobachevsky.yml`
  で gr_satellites を動かし（`GrSatellitesBackend`、高速は `GrFileDecoder`。詳細は [telemetry.md](telemetry.md)）、
  `--kiss_server` で得た生フレームを `_on_gr_frame()` が HEX 表示し、`find_ssdv_packet()`（フレーム内の
  `55 66` / `55 67` ＋ CRC-32）で**通常の SSDV パケット**を探して標準の `SsdvDecoder` へ渡す（CCSDS/DSLWP 用の
  `_gr_ssdv_decoder` は使わない）。共通化したのは `_feed_standard_ssdv()`（AX.25 モードのフレーム処理と同じ関数）。
- ライブ（SDR 必須）と、「速度: 高速」の IQ 録音一括デコードに対応（`_GR_MODES` / `_FAST_DECODE_MODES`）。
  Lobachevsky の送信機を選ぶとモードが自動で切り替わる（`_auto_select_ssdv_mode()`）。衛星コンボは Lobachevsky だけで、
  「SSDV (AX.25)」の一覧からは外した（`_mode_norads()`）。ボーレート欄は AX.25 専用のままグレーアウト。
- **未確認**: 2026-10-19 の録音（25 フレーム）は全てテレメトリー（GNSS・EPS・ビーコン）で SSDV は 0 件。SSDV を送る
  時の実際のフレーム形式は不明で、**フレームサイズが 74 バイト固定**のため、256 バイトの SSDV パケットが別サイズ／
  複数フレームに分割されて送られるなら、このままでは画像にならない（その場合は SSDV が出た録音で調整する）。
  通常のテレメトリーのフレームも「受信フレーム」に出るが、SSDV パケットとしては数えない。
- モード名は英語のみ（翻訳対象外）。ツールチップとステータス文は日本語訳あり。
- テスト: `tests/test_sstv_tab.py` の「GEOSCAN 9k6 SSDV」節（自動選択・衛星一覧・起動・フレームの供給・高速デコード）。

#### GEOSCAN モードの Geoscan-5（NORAD 64891）対応（2026-12-21 実装）

**Geoscan-5 の画像は SSDV ではない**。2026-12-20 18:47Z の録音（GPD の DB `telemetry_log` に gr-satellites が復号済みの
26 フレーム）から、9k6 GFSK のカメラ画像は**位置指定付きの生 JPEG チャンク**だと判明した（`src/comms/sstv/geoscan_image.py`）:
`0f 98 <size> <info> ee 31 <画像ID 3B> <u32 LE オフセット> 02 00 <データ> 00 00 00`。データ長は `size-13`
（満杯は 54 B）、オフセットは JPEG ファイル内の位置（54 の倍数）、最後のチャンクに `FF D9`。実フレーム 26 個は
1 枚（全 6679 B・124 チャンク）にまとまった。`0f 98 46 05 bd 42/43` は GNSS（`geoscan.ksy`）で別物。

- SSDV タブの「SSDV (GEOSCAN 9k6)」に Geoscan-5 を追加（衛星コンボは Lobachevsky と Geoscan-5。ライブ・高速デコード・
  HEX 貼り付けに対応）。Geoscan-5 では `find_ssdv_packet` ではなく `GeoscanPictureAssembler` にチャンクを渡し、
  JPEG ヘッダー（オフセット 0 の `FF D8`）が揃った時だけ画像を表示する。進捗は状態欄に「26/124 chunks, JPEG header missing」。
- **専用の FSK 検波器（同日）**: Geoscan-5 では gr-satellites を使わず `src/comms/sstv/geoscan_fsk.py` を使う
  （ライブは `GeoscanFskSdrDemod`、「高速」は `GeoscanFskFileDecoder`）。gr-satellites（FM 弁別器）は 2026-12-20 の
  録音（約 540 フレーム送信）で 26 フレームしか復号できなかったが、**2 つのトーンが 9.6 kHz 離れた 9600 baud
  （変調指数 1＝MSK ではない）**なので、直交する 2 トーンのエネルギーを比べる非コヒーレント検波にした。
  搬送波を 0.25 秒ごとにスペクトル重心で追従 → 8 サンプル/シンボルへリサンプル → 全タイミング位相・両極性で同期語
  `0x930B51DE`（誤り 5 ビットまで）を探し → CC11xx の PN9 を外して CRC-16 を確認。CRC が通らない時は、最も弱い 16 ビット
  のうち**最大 2 ビットを CRC のシンドロームで訂正**する（候補が 1 つに決まる時だけ。3 ビット以上は誤訂正が実録音で出たため廃止）。
  訂正したフレームは既知の種類（BEACON / GNSS / 画像チャンクでオフセットが 54 の倍数）の時だけ採用する。
  同じチャンクが複数届いて内容が違う時は、訂正ビットの少ない方を採る（`GeoscanPicture.repairs`）。
  実録音 1 本は 12 秒で処理でき、**55 フレーム・54 チャンク**（gr-satellites は 26）。gr-satellites の 26 フレームと
  重なる 25 チャンクは内容が完全一致、不一致 0。gr-satellites が復号した 1 フレームだけは取りこぼす。
- **未確認／限界**: 実録音の通過ではオフセット 1782 以降の 26 チャンクだけで、JPEG ヘッダーのチャンクは一度も
  受信できていない（このため画像はまだ 1 枚も表示できていない。新しい検波器でも先頭は 22 チャンク目以降）。同じ画像は約 20 秒周期に 4 回
  送られ、通過 3 回分は弱くてほとんど復号できない。**4 回分の軟判定ビットを重ねて合成する（最大比合成）**のが次の手。Lobachevsky が同じ形式かも未確認。

**4 回の繰り返しの軟判定合成を試した結果（2026-12-21、アプリには未実装・オフライン試作のみ）**

- **送信の時間構造は決定的**: フレーム周期 T = 0.0757357 s（727.1 bit 分）、チャンクは 0→123 の順に連続して送られ、
  サブバーストの間（約 1.7 s ごと）に**必ず 0.520 s の空き**が入る。空きの位置は通過ごとに違う（G4 は k=0–21 / 22–44 / 45–65 / 66–86 /
  87–107 / 108–123、G2 は 0–17 の後に空き）。同期イベントを「同じ位相の連なり」に分け、連なりをつなぐ時は
  `round((Δt − j·0.520)/T)` で空きをまたいだスロット数を決められる（CRC 通過 30 フレームすべてと一致、不一致 0）。
  絶対番号は既知ヘッダー（先頭 15 B・末尾 3 B）との一致度の投票で決め、各グループの最後が k=123 になることと合う。
- **各グループ・各スロットの軟判定を、既知ビットとの一致度から求めた SNR で重み付けして足し合わせて**復号すると、
  CRC が通るチャンクは 54 → 73 に増えた。だが**先頭の k=0–21（JPEG ヘッダー）は 4 回分を足しても CRC が通らない**
  （既知ビットの一致度は 0.6〜0.75 と悪くないのに、データ部に数ビット誤りが残る）。
- **JPEG の中身が判明**: CRC を通らない軟判定バイトでも構造は読める。`ff db`（量子化表）・`ff c4`（ハフマン表）・
  `ff c0`（SOF: **640×480、4:2:2**）・`ff da`（SOS）が並ぶ。ファイルは**SOI と量子化表 0 の先頭 29 バイト（計 36 バイト）が
  欠けた形**で始まり（チャンク 0 のデータ先頭は量子化表 0 の途中）、エントロピー符号化データは**オフセット 623 から**。
  量子化表は IJG 標準の **品質 72 前後**、ハフマン表は標準（Annex K）。標準ヘッダーを自分で組み立てて 623 以降を
  続けると Pillow で 640×480 として復号できた。**画像は全面が真っ黒**（暗い所を撮ったとみられる）。
  ヘッダー 54 バイト分（量子化表 1 と最初のハフマン表の間、オフセット 104–158）は内容不明（組み立てでは省いた）。
- アプリに入れなかった理由: 合成しても画像本体の先頭（k=11–21）が揃わず、揃ったとしても全面黒の 1 枚だけが根拠の
  「ヘッダーは固定」という仮定になる。次に別の画像（黒以外）を受信できた時に、同じ仮定で再度試す価値がある。

#### SSDV (AX.25) モードの Marina（NORAD 69920）対応（2026-12-23 実装）

**Marina（OM9MAR、Spacemanic）の画像は SSDV ではない**。AX.25 の UI フレームの情報欄が CSV テキストで、
`IMG,<日時>,<uid>,<パケット番号(1始まり)>,<総数>,<base64 の断片>` の形（衛星側チームの公開ツール
`sm-ham-image-reconstruct`（gitlab.com/spacemanic-public/satellites/marina）の README が仕様）。同じ uid・同じ総数のパケットが 1 枚
で、断片は既定 128 バイト（base64 172 文字、最後のパケットだけ短い）。JPEG（`FF D8 FF`）と PNG に対応する。

- 実装: `src/comms/sstv/marina_image.py`（`MarinaPictureAssembler`）。**生のフレームから `IMG,` を正規表現で探す**ので、どの
  TNC/復調経路（Direwolf・コヒーレント MSK）から来たフレームでも使える。欠けたパケットは 0 で埋め、1 番のパケットが揃えば
  `QImage.fromData` で途中経過も表示（Geoscan-5 と同じ流儀）。
- SSDV タブの「SSDV (AX.25)」モードの衛星コンボに Marina（69920）を常時表示（SatNOGS の Marina の SSDV 送信機は inactive のため）。
  ライブ受信・高速デコード（9600 baud のコヒーレント MSK）・HEX 貼り付けのどれも `_on_ax25_frame` / `_on_hex_pasted` 経由で処理する。
  98293 は同じ衛星の非表示の重複なので対象にしない。
- Baud: 「SSDV (AX.25)」モードで Marina を選ぶと **Baud を 9600 に自動設定**する（モード切替・衛星選択・送信機選択のたび。
  Marina の SSDV 送信機は baud を名乗らず 1200 になってしまうため。Baud は APRS タブと共有の設定）。
- **未確認**: 実際の Marina の画像受信はまだない（SatNOGS では SSDV 送信機が inactive）。形式は公式ツールの README だけが根拠。
  テスト: `tests/test_marina_image.py`、`tests/test_sstv_tab.py` 末尾。

#### SSDV (2FSK 800bps) モード — HADES-SA（2026-10-12 実装）

**きっかけ**: 2026-10-12 12:54 JST の HADES-SA（NORAD 68446、436.875 MHz）の IQ 録音で、TCA 付近に SSDV らしき波形が
あるのに「SSDV (AX.25)」では画像が出なかった。解析の結果、**AX.25 でも CCSDS でもない、生の 2FSK** だった
（SatNOGS DB の「FSK 800 bps 1600 Hz separation」＝AMSAT-EA の GENESIS FSK）。

**信号の構造**（実録音から確定）:
- 800 baud 2FSK、トーン間隔 1600 Hz（変調指数 2）。**ビット 1 が低い方のトーン**。
- パケット = 標準の 256 バイト SSDV パケットから先頭の `55 66` を除いたもの。コールサイン欄が `BF 35 FB A3` で、
  先頭の `BF 35` が事実上の**同期語**（AMSAT-EA の Genesis 系フレーミングそのもの。下記「公式仕様書」）。同期語の後に 252 バイト、その後 `0x55` のフィラー。**`55 66 BF 35` + 252 バイト**に
  すると標準 SSDV パケットになり、CRC-32（`zlib.crc32(packet[1:220])`）もこの前置きで初めて合う
  （CRC を逆算してコールサインが `BF35FBA3` と判明）。
- 画像 ID 32、320x240、品質 7。約 2.7 秒に 1 パケット。録音（約 150 秒の信号）から 20 パケット（0〜19、14 番欠落）＝
  画像の上部のみ復元。後半はビット誤りが RS の訂正限界（16 バイト）を超えて落ちた（弱信号）。

**実装**: `src/comms/sstv/fsk_ssdv.py`（`FskSsdvStream` / `FskSsdvSdrDemod`、`CoherentMskSdrDemod` と同じ
`pipeline.subscribe()` パターン）。SDR 専用（サウンドカード入力は非対応）。
- 12.5 kHz へストリーミング間引き（`resample_poly` + オーバーラップセーブ）→ 6 秒窓（3 秒ずつ進める。窓の前半の同期語だけ
  採用）→ スペクトルから 1600 Hz 離れたトーン対を探索（±5.5 kHz、中央値より約 7 dB 以上）→ 各シンボルを両トーンと
  相関して大きい方を採用（タイミング位相は判定余裕が最大のもの）→ 両極性で `BF35`（誤り 2 ビットまで）を検索。
- CRC-32 が合えば verified。合わなくても、同期語の誤りが 1 ビット以下で SSDV ヘッダーが妥当（幅・高さが 1〜64）なら
  `ssdv` の Reed-Solomon 訂正に任せるため渡す（実録音の約 3 割のパケットが訂正を要した）。
- タブ側（`SstvTab._on_fsk_packet`）: 生パケットに 16 進表示し、標準の `SsdvDecoder` に渡す。CRC が合った
  `(画像ID, パケットID)` は記録しておき、**後から来たビット誤りのコピーが良いパケットを上書きしない**ようにする。
- モード名は `SSDV (2FSK 800/200bps)`（旧 `SSDV (2FSK 800bps)`、英語のみ）。**200 bps / 1125 Hz 版も同じモードで復号する**（2026-11-13 追加、下記）。

**検証**: 実録音（250 kHz、0.25 秒ブロックでストリーミング）で `ssdv -d` が 19 パケットを復元（オフライン解析と同数、
160 秒分の処理に約 2 秒）。合成 2FSK でのテストは `tests/test_fsk_ssdv.py`（scipy 必須。SNR 8 dB・同調ずれ・
ブロックサイズ非依存・雑音のみで誤検出なし）。**ライブ受信の実機検証はまだ**。

**弱信号パケットの救済の調査（2026-10-12）**: 同じ実録音で、後半（380 秒以降）のパケットが落ちる原因を調べた。
- **採用: パケットごとのタイミング再調整**（`refine_packet`）。6 秒窓で 1 つだけ決めたシンボルタイミングは、局所的に
  1 サンプル程度ずれることがあり、14 番のパケットがこれで落ちていた。同期語の位置から ±2 サンプルを 0.5 刻みで試し、
  トーンのエネルギーが最大になる位置で再スライスする。これで 19→20 パケット（14 番が `ssdv` の RS 訂正で復元）。
- **不採用: コヒーレント検波**（判定指向の位相追跡。2 トーンの位相差 ψ を別に推定する実装まで試した）。非コヒーレントと同等〜
  やや悪化（19→17）。衛星の搬送波位相が安定していないとみられる。
- **不採用: 消失（erasure）つき RS 復号**。低信頼バイトを消失扱いにして 32 バイトまで訂正できる RS(255,223) の
  誤り・消失復号器を自作して検証した（符号パラメーター: 既約多項式 0x187・第一根 112・原始元 α^11・パリティ 32、符号語は
  `packet[1:256]`。全パケットのシンドロームが 0 になることを実録音で確認）。**この録音では 0 パケットも増えなかった**
  （復元できるものは 0 消失で足りる）。誤りは低信頼バイトに集中していた（誤りの出るバイトの信頼度は低い）ので、
  フラグの付け方の問題ではない。
- **後半が復元できない原因**: 380 秒以降は Es/N0 が約 7〜8 dB（非コヒーレント 2FSK で BER 約 2〜3%＝1 パケット 40〜50
  バイト誤り）。RS の限界（16 バイト誤り、フラグ付きでも 32）を超えている。非コヒーレント 2FSK で BER 1% 弱にするには
  Es/N0 約 11 dB が要るため、約 3 dB 足りない。ソフト判定の RS 復号でも 1〜2 dB 程度なので、アンテナ側（指向性アンテナ・
  LNA）の改善が現実的。次回のパスで 3 dB 良ければ後半も取れる見込み。

**SNR の実測と他局の受信状況（2026-10-12）**: 「後半は信号が弱すぎる」の推測を、数字で確かめた。
- **推定器の較正**: 12.5 kHz の合成 2FSK（既知の Es/N0）で、パケットごとの Es/N0 推定器（選ばれたトーンの平均エネルギーと
  選ばれなかったトーンの平均エネルギーから算出）が ±0.2 dB で合うことを確認した。同じ合成信号でのパケット復元率（RS 訂正のみ）は
  **Es/N0 8 dB で 0%、9 dB で約 45%、10 dB 以上で 100%**（BER はそれぞれ約 2.1%、0.9%、0.3%）。
- **実録音**: 同じ推定器を 1 パケットごとに当てると、SSDV 開始（326 秒）から 377 秒までは 10〜14 dB で、復元できた 20 パケットと
  一致する（9〜10 dB 付近でも復元できているのは合成と整合）。**380 秒以降は 5〜8 dB（最良でも 394 秒の 9.5 dB）**で、
  復元しきい値の約 10 dB に **3.5〜5 dB 足りない**。信号は 250 シンボル単位でも滑らかに変化し、深いフェージングは無かった
  （弱いのではなく単純に弱い）。したがって消失つき RS やソフト判定（1〜2 dB の見込み）では 380 秒以降の大半は届かない。
  8〜9.5 dB の数パケット（391・394・396 秒付近）だけが、ソフト判定でも取れるかの境界。
- **他局**: SatNOGS Network で同じパス（2026-10-12 04:54Z 前後）を観測した局は 2 つ（局 4856: 最大仰角 72°、局 5049: 22°）。
  どちらも**デコードされたフレームは 0 件**（demoddata 0）。ただし SatNOGS 側に 800 bps の SSDV デコーダーは無いので、
  「他局も取れていない」ではなく「他局はそもそもデコードを試みていない」ことしか分からない。他局の受信ができていた証拠は無い。

**AMSAT-EA の公式仕様書で確定した内容（2026-10-12、再訂正）**: 「HADES-SA SpinnyONE Transmissions Description」V1.0
（2026-02-06、15 ページ、英語版 https://www.amsat-ea.org/app/download/14191564/AMSAT+EA+-+HADES-SA_SpinnyONE+Transmissions+Description.pdf、
スペイン語版もある。AMSAT-EA の Projects ページ https://www.amsat-ea.org/proyectos/ から入手）が存在し、全パケットが定義されている。
**先に「Genesis ではない・根拠なし」と書いたのは誤り**（仕様書を読む前の推測。実際は Genesis 系そのもの）。
- **変調**: FSK、トーン間隔 800 bps のとき 1600 Hz／200 bps のとき 1125 Hz、**低い方が 1（mark）**、最大 1600 bps まで
  コマンドで変更可。最初の 3 か月は 800 bps、その後は月ごとに 800 bps と 200 bps を交互に切り替える。
- **フレーム**: トレーニング（`AA…` 128 ビット）＋同期 `BF35`＋`size`（8 ビット。type/address 以降のバイト数）＋
  `type`（4 ビット）＋`address`（4 ビット。HADES-SA は 3）＋データ＋チェックサム。MSB ファースト。
  **type と address 以外**（sync・size は除く。CRC も除く）は 1+x^12+x^17 の乗算型スクランブラー（初期状態 0x2C350000）がかかる。
  CRC は **CRC-CCITT-FALSE**（多項式 0x1021、初期値 0xFFFF）で、**type フィールドから**データ末尾まで。
- **パケット種別**: 1=電源、2=温度、3=ステータス、4=電源レンジ、5=温度レンジ、8=アンテナ展開、9=拡張電源（INA）、
  **10=SSDV**、**11=CODEC2 音声**、12=軌道要素（TLE）、13=PN9 ランダムデータ（リンク品質）、14=時系列、15=BBS データ。
  6・7 は未使用。
- **SSDV（type 10）**: 空中では `55 55 … 55 66 BF35 FB A3 …`。SSDV の `55 66`、コールサイン欄の `BF35 FBA3` が、
  実は同期語（BF35）・size（251=0xFB）・type/address（0xA3）に当たる。仕様書の SSDV の表（画像 ID・パケット ID・幅・高さ・
  フラグ・MCU オフセット・MCU インデックス・205 バイト・CRC-32・256 ビット FEC）は、先に実録音から割り出した構造と一致。
  画像 ID は 0 から始まり、カメラが使えないときは内蔵の画像 ID 0 を送る。
- **CODEC2（type 11）**: size=37（`25`）、type/address=`B3`、フレーム番号 1 バイト（1 ずつ増える）、生の CODEC2 データ
  280 ビット。**チェックサムは無い**（CRC が合わなかったのは当然）。録音の 307〜320 秒の 38 バイトのフレーム 28 個が
  これ（高エントロピーだったのも CODEC2 のため）。**これまで「正体不明」としたものは CODEC2 音声フレーム**だった。
  先に CRC16 が 1 件通った 17 バイトのパケットは偶然の一致で、この録音に type 1〜5 のテレメトリは含まれていなかった
  （type 9・8・14 が 1 つずつ見えたが、同期語の誤りや SSDV のビット化けと見られる）。
- **送信シーケンス**: 20 秒スロット（バッテリー低下時は 30 秒）。電池が満タンの場合は status → temp → power → (bbs →)
  power_range → temp_range → ephemeris → voice_codec2 → payload(SSDV) …の順で循環し、約 6〜9 分ごとに time_series・
  bbs・deploy・pn9 が入る。録音でも CODEC2（307〜320 秒）の次に SSDV（326 秒〜）が来ており、この順序と合う。
- **gr-satellites との関係**: gr-satellites の `HADES-R` フレーミングは同じ BF35・スクランブラー・CRC だが、種別ごとの
  長さの表が HADES-SA と異なる（type 3: HADES-R 29/HADES-SA 41、type 15: 41/73、type 10・11 など）ため、そのままでは
  type 1・2・4・5・8・9・12・14 は通っても、3 と 15 は取れず、10・11 は不正に扱われる。`HADES-SA` の項目は
  gr-satellites のカタログ（satyaml）に無い。Telemetry タブで扱うには、HADES-SA 用の長さの表を持つ定義が要る。
- **AMSAT-EA の配布物**: UZ7HO Soundmodem for HADES-SA（Windows）、SSDV ユーティリティ、CODEC2 ユーティリティ、
  SatNOGS テレメトリデコーダー（Linux/Windows）。

**200 bps の SSDV（2026-11-13 追加）**: 2026-11-12 18:04Z の録音（`68446_HADES-SA_20261112T180445Z.iq.wav`、682 秒）で、
0 Hz 付近（ドップラー補正されていない録音。トーンは +0.7〜+2.6 kHz をドップラーで流れる）に「平行な細い 2 本線」が出ていた。
間隔 約 1150〜1160 Hz、約 5 ms ごとにオン/オフ（シンボルクロックが 200.0 Hz にきれいに立つ）の **200 baud 2FSK**。
同期語 `BF35` の直後が `FB A3`（size=251、type=10=SSDV、address=3）で、約 10.24 秒（2048 ビット ÷ 200）おきに画像 ID 176・
320x240 のパケットが連番で並んでいた。つまり **800 bps と同じ SSDV を 4 倍遅く送っているだけ**（Digital Voice の 200 bps 版と同様）。
- `FskSsdvStream` が毎回両方式を試す。800 bps は従来の 6 秒窓・3 秒送り、**200 bps は 14 秒窓・3.5 秒送り**（1 パケットが
  約 10.3 秒かかるため、窓の前半 3.5 秒に同期語があれば残りに 1 パケット分入る）。トーン間隔は 1050〜1250 Hz を 10 Hz 刻みで探す
  （`SLOW_SEPARATIONS`、実測 1150〜1190 Hz）。`decode_window(seg, baud, separations, step_symbols)` に一般化し、
  `symbol_energies` / `best_phase` / `refine_packet` / `sync_candidates` は 800 bps の既定値のまま `sps` / `step_symbols` を受け取れる。
- 実録音: 11 パケット検出（CRC 合格 1・残りはビット誤り）→ アプリの `rs_ssdv.decode` で 8 パケット（11・12・13・15・16・17・18・19）が CRC-32 まで合う。
  パケット 14・20 は訂正限界超え、24 は偽検出。**この録音では画像の先頭側（パケット 0〜10）が受信できておらず、画像としては復元できない**
  （信号が約 190 秒以降にしか出ない。弱信号。S/N は数 dB）。
- 合成テスト: `tests/test_fsk_ssdv.py`（200 baud・トーン間隔 1160 Hz・ドップラードリフト 3.8 Hz/s・S/N 12 dB、雑音のみで誤検出なし）。
- モード名を `SSDV (2FSK 800/200bps)` に変更（タブの説明文・`.po`/`.pot`・`.mo` も更新。最後に選んだ衛星の保存キー `…:<モード名>` が変わるため、一度だけ選び直しになる）。**ライブ受信は未検証**。

#### Digital Voice タブ — HADES-SA の CODEC2 音声（2026-10-12 実装）

**メニュー: Communications > Digital Voice**（`src/ui/digital_voice_tab.py`、`COMMS_TAB_CONFIG["voice"]`）。HADES-SA
（NORAD 68446、436.875 MHz、800 baud 2FSK）が衛星の BBS から繰り返し送る CODEC2 700C の音声メッセージ（最大約 15 秒）を、
SDR で受信して一覧・再生・MP3 保存する。入力は SDR のみ（サウンドカードは非対応）。SDR 接続で自動開始、「Decode IQ Recording…」
（SSTV タブと同じ SDR Control の Open…）で録音も復号できる。名前は「デジトーカー」と呼ばれるカテゴリーに近いが、FM 音声ではなく
CODEC2 のデジタル音声なので「Digital Voice」とした。

**データ形式**（AMSAT-EA の仕様書 V1.0 ＋ 公式 Soundmodem `hadessa.dll` の逆アセンブルで確定。仕様書だけでは足りなかった）:
- type 11 パケット = 同期 `BF35`、size `0x25`（37）、type/address `0xB3`、フレーム番号 1 バイト（メッセージ内で 0, 1, 2 …）、
  データ 35 バイト（280 ビット＝CODEC2 700C 10 フレーム）。**CRC は無い**。1 パケット 0.4 秒。
- **データ 35 バイトは固定の 35 バイトのマスクと XOR されている**（`comms/voice/hades_voice.py` の `MASK`。仕様書には
  書かれておらず、`hadessa.dll` の `visualiza_codec2` に埋め込まれていた）。乗算型スクランブラーではない
  （最初に試したスクランブル解除は誤り。マスクの XOR を外すまで、声のような音が出るのに聞き取れなかった）。
- XOR を外したあと 28 ビットずつ 10 フレームに分け、各フレームを 4 バイトに（下位 4 ビットを 0 で）揃えたものが
  `c2dec 700C` / libcodec2 の入力（公式の `add_padding_codec2` と同じ。モードは公式 `run_codec2.bat` でも 700C）。
- 公式の結合ツールは、パケットごとの 40 バイトをフレーム番号順に並べ、欠けた番号は 40 バイトの 0 で埋め、
  CODEC2 の `.c2` ヘッダー（`C0 DE C2 01 02 08 00`）を付ける。本アプリは同じことを PCM 上で行い、欠けたパケットは 0.4 秒の無音にする。

**200 bps の下り（2026-10-31 追加）**: SatNOGS の「FSK 200 bps 1125 Hz separation」（GENESIS FSK・200 baud）にも同じ
type 11 の音声パケット（`BF35` ＋ `25 B3 nn` ＋ 35 バイト）が、**4 分の 1 の速さ（1.6 秒に 1 パケット）**で載る。2026-10-30 の
実録音（`68446_HADES-SA_20261030T180023Z.iq.wav`、録音の 266〜324 秒）で、連番 0〜36 の 37 パケット＝1 メッセージを全部復号できた。
トーン間隔は公称 1125 Hz に対し **1150〜1190 Hz** と測れたので、`find_tones(separations=…)` で 1050〜1250 Hz を 10 Hz 刻みで探す。
`FskVoiceStream` は 800 bps と 200 bps の両方を毎窓で試す（`VoicePacket.interval_s` が 0.4 s / 1.6 s）。メッセージの番号補正と
区切り（`gap_s`）はこの間隔で行う。**音声（CODEC2）としての再生・文字起こしは実録音ではまだ確認していない**。200 bps の下りに
SSDV や他のテレメトリーが載るかも未確認（この録音は音声だけ）。

**UNNE-1B モード（2026-12-23 追加）**: Mode コンボは「HADES-SA 2FSK 800/200bps」（旧「2FSK 800/200bps」）と「UNNE-1B 2FSK 200bps」の 2 つ（`hades_voice.PROFILE_UNNE1B`）。
2026-12-23 の第 4 水曜の録音（`101101_UNNE-1B_20261223T011524Z.iq.wav`、録音の 407〜460 秒）に、UNNE-1B 自身の CODEC2 音声が
**200 baud・トーン間隔約 1.7 kHz（約 +830 / −860 Hz）・`BF35` ＋ `25 FC nn` ＋ 35 バイト（CRC なし）**で連続して載っていた
（1.6 秒ごとに 1 パケット、27 パケットを取得）。HADES-SA の type 11（`B3`）とは種類/アドレス byte だけが違い（`FC` ＝ type 15・アドレス 12）、
トーン間隔が 1125 Hz 版より広い。10/18 の録音の音声は CRC つき 39 バイト（サイズ byte なし）で Telemetry タブ経由だったので、**形式が
変わった／混在している**。このため従来の 2 経路（デジタル音声タブ自身の復調＝type 11 のみ・1050〜1250 Hz、Telemetry タブ＝CRC 必須）の
どちらも受け付けなかった。UNNE-1B モードは 1600〜1800 Hz のトーン間隔と `0xFC` を受け付け、200 bps のみ復号する（HADES-SA モードは
従来どおり）。番号はビット誤りがあり得る（CRC なし）ので、HADES-SA と同じ到着時刻による補正を使う。**SatNOGS へのアップロードは
HADES-SA 専用（NORAD 68446）のため UNNE-1B モードでは行わない**。実録音の切り出し（50 kHz）で 27 パケットを確認、
合成信号のテストを `tests/test_hades_voice.py` に追加。**タブでの復号はユーザーが確認済み（2026-12-23。ライブ受信かどうかは未確認）**。
手作業で復号した 11 秒の音声はスペイン語（ドン・キホーテの朗読風）。

**翻訳（2026-10-31 追加）**: Speech-to-Text サブタブは上下 2 段で、下段に認識結果の翻訳を出す（`comms/voice/translate.py`）。
翻訳先は下段のコンボで選ぶ（既定は UI 言語。`app_settings` の `voice_translate_target`）。**自動翻訳**チェック
（`voice_translate_auto`）で認識直後に翻訳し、**🌐 Translate** ボタンで手動でもやり直せる。翻訳はメッセージごとに言語別に保持し、
認識した言語と翻訳先が同じなら送らない。翻訳は **MyMemory**（`api.mymemory.translated.net`、キー不要の公開 API。無料枠は IP あたり約 5000 文字/日、1 リクエスト 500 文字まで）を
`httpx` で呼ぶ（450 文字ごとに分割。原文の言語は `Autodetect`＝Whisper が誤判定した言語コード（実例: スペイン語を `gl` と判定）に引きずられない）。
**認識したテキストが MyMemory に送られる**（ボタンの説明に明記）。失敗しても認識結果は残り、下段は空のまま状態表示に理由を出す。
無料枠を使い切る（`MYMEMORY WARNING` / 429）と「しばらくしてから押してください」と出す。
**Google 翻訳のキー不要窓口（`translate.googleapis.com/translate_a/single?client=gtx`）は使えない**: 2026-10-31 に GPD で
`httpx` から呼ぶと、同じ回線の curl が 200 でも「Sorry…」の自動アクセス防止ページ（429）が返った。再試行では直らず、回避（UA 偽装等）は
しない方針。恒久策が要るなら公式 Cloud Translation（API キー）への切り替え。

**認識する言語（2026-10-31 追加）**: Recognize の隣の「Recognition language」コンボで、Whisper の言語を固定できる（既定 Auto＝判定させる。
`app_settings` の `voice_recognize_language`）。短い・雑音のあるメッセージでは判定が割れる（同じ録音が IQ からは `es`、MP3 経由では
`gl`＝ガリシア語になった。IQ 側も確率 0.52 の僅差）ので、HADES-SA のスペイン語朗読は Spanish に固定すると安定する。

**画面（2026-10-12 修正）**: SSTV タブと同じ構成。
- 上部: **Mode** コンボ（今は `2FSK 800bps` のみ）、入力表示（SDR のみ）、Auto-save MP3。
- **CSV 取込（2026-12-11、`comms/voice/csv_import.py`）**: 下端の「📥 Import CSV…」。SatNOGS DB のフレーム CSV から
  音声パケット（37 バイト、先頭 `B3`=HADES-SA／`FC`=UNNE-1B）だけを拾う。衛星は同じ保存メッセージを何日も
  繰り返し送るので、**ファイル全体の全局の受信を合わせる**: 30 秒の無音と「同じ番号で中身が 20% 超違う」で
  1回ごとの受信に分け、3 パケット以上が一致する（共通番号の 60% 以上）受信を同じメッセージに統合し、番号ごとに
  最も多い版のビット単位多数決を採る。**番号 0 から最後まで欠けのないメッセージだけ**を一覧に出す（出現が他の
  番号の 1 割未満の番号は番号化けとみなす）。末尾のパケットを誰も受けていない場合は短いまま完成扱いになる。
  CSV の時刻は 1 秒刻みなので番号の時刻補正はしない。取り込んだ分は SatNOGS に送らず、
  MP3 の自動保存もしない。
- 右側の **Quick Comms Control の入力コンボ**に、Digital Voice の送信トランスミッターがある衛星（今は HADES-SA だけ）が出る
  （`COMMS_TAB_CONFIG["voice"]`、`is_digital_voice_transmitter`＝NORAD 68446 の **GENESIS FSK 800 bps** の下り）。選ぶとその
  トランスミッターが Radio Control で選ばれる。
- 左のサブタブ: **Raw Packets**（受信パケットを 1 行ずつ、送信されたままの形で 16 進表示）と **Speech-to-Text**（選択した
  メッセージの音声認識結果。`🗣 Recognize` で実行。`faster-whisper` は**必須の依存**（`pyproject.toml` の dependencies。PyInstaller は
  `scripts/fbsat59.spec` で `faster_whisper`・`ctranslate2`・`tokenizers`・`huggingface_hub`・`av` を `collect_all` で同梱）。Whisper `small`
  のモデル約 460 MB だけは大きいので同梱せず、初回の認識時にユーザーデータ（`whisper/`）へ自動ダウンロード）。右は受信メッセージの一覧（ダブルクリックで再生）。
- 下部のボタン: **📂 IQ Recording…**（SDR Control の Open… と同じ。ファイル選択→録音全体のスペクトログラムが開き、
  クリックした位置から再生→復調器に流れる）、**▶ Play…**（音声化済みの MP3/WAV を選んで再生。既定は
  `<Music>/FBSAT59-Voice`）、■ Stop、💾 Save MP3…（選択中のメッセージ）。

**実装**:
- `comms/voice/hades_voice.py`: `FskVoiceSdrDemod`（`pipeline.subscribe()` で生 IQ を購読）。2FSK の復調は SSDV の
  `comms/sstv/fsk_ssdv.py`（間引き・トーン探索・シンボル判定・パケットごとのタイミング再調整）と共通。同期語の誤りは
  1 ビットまで、size=37・type=11・番号 200 以下を満たすものだけ採用（CRC が無いので、この 32 ビット近い条件が唯一の関門）。
  `VoiceMessageAssembler` は、番号が戻る／3 秒間パケットが無いときにメッセージを区切る。
- `comms/voice/codec2.py`: libcodec2 を ctypes で読み込む（LGPL。リンクはしない）。探索順はユーザーデータの `codec2/`、
  凍結アプリの同梱、**gr-satellites の環境**（Telemetry タブの導入物に libcodec2 が入っている）、システム。
  **libcodec2 のアプリ同梱（CI でのビルド）はまだ**。見つからない場合は「libcodec2 not found」と表示する。
- `comms/voice/mp3.py`: lameenc で MP3 化（8 kHz の MP3 は再生環境により聞けないので 16 kHz へ変換）。
  自動保存は `<Music>/FBSAT59-Voice/Voice_YYYYMMDD_HHMMSS.mp3`（チェックボックスで切替、3 パケット以上のメッセージのみ）。
- 再生は `sounddevice` でシステム既定の出力（無線機の送信音声には絶対に流さない）。

**検証**: 実録音（2026-10-12 04:54Z、307〜320 秒の 14.8 秒、パケット 3〜36 のうち 30 個）で、ストリーミング復調が
手作業の解析と同じパケットを返し（処理時間は 30 秒分で約 1 秒）、復号した音声は何語か分かる程度に聞こえる。Whisper `small` は
スペイン語として認識し、断片が『ドン・キホーテ』第 1 章の見出し（"Que trata de la condición y ejercicio del famoso hidalgo
don Quijote de la Mancha"）と一致した（衛星の既定メッセージとして『ドン・キホーテ』の一節が入っていると紹介されている）。
**SatNOGS アップロード（2026-12-11）**: 最下行の「IQ Recording…」の左の ON/OFF ボタン（設定は Telemetry タブと共通）。
このタブが復調したパケットを NORAD 68446 として送る。形は電波に出たまま（マスク付き）の `B3`＋番号＋データ 35 バイト
（size バイトなし）。SatNOGS DB の HADES-SA の 1 週間分の CSV（2026-12-11 取得、音声 37 バイトが 3,884 フレーム）で
形を確認した: 登録データは**マスク付きのまま**（そのままだとビット分布が一様で、マスクを外すと CODEC2 の偏りが出る）。
音声パケットには CRC が
ないので、誤りがあっても送られる。Telemetry タブから渡される UNNE-1B の音声は送らない。時刻は、高速デコードでは
ファイル名の開始時刻＋録音内の位置（開始時刻が無ければ送らない）。

`tests/test_hades_voice.py`（合成 2FSK・マスク・アセンブラー・タブの購読／一覧。復号とストリームは libcodec2／scipy が無ければ skip）。
**ライブ受信の実機検証と、libcodec2 の同梱はまだ**。

**IQ 再生で何も出なかった不具合の修正（2026-10-12）**: 実機 IQ の再生で「音声認識も音声の作成もできない」と報告があり、
同じ録音を `SdrFileDevice`＋`SDRPipeline`（実際の再生経路）でタブに流して再現した。原因は 3 つ。
- **メッセージが細切れになる**: 旧実装は「パケット番号が戻ったら新しいメッセージ」としていたが、type 11 には CRC が無いため
  番号に 1 ビット誤りが入ると別メッセージになり、30 パケットが 3 つの断片（6/16・8/31・14/37）に割れた。**番号はタイミングから
  修復する**ように変更（パケットは 0.4 秒間隔なので `番号 − 到着時刻/0.4` は全パケットで一定。その中央値から外れた番号は、
  到着時刻が示す番号に置き換える）。メッセージの区切りは「番号が戻る」ではなく、**ストリーム時間で 4 秒パケットが無い**こと
  （次のスロットは別種のパケット）。復調器はパケットの開始時刻（`VoicePacket.t`）を出す。修正後は 1 メッセージ・30/37 パケット・14.8 秒。
- **パイプラインが作り直されると受信が止まる**: 再生・再接続で MainWindow が新しい `SDRPipeline` を作っても、タブが古い
  パイプラインに購読したままだった。`_start_reception()` で現在のパイプラインと違えば購読し直す。
- **開発環境に faster-whisper が入っていなかった**: `pyproject.toml` に足しただけで、既存の `.venv` には未導入だった
  （`pip install -e .` が必要）。音声認識は「利用できません」と出る。

**libcodec2 の同梱（2026-10-12）**: インストール済みアプリでも音声化できるよう、libcodec2 をアプリに同梱する。
`scripts/build_codec2_bundle.py` が conda-forge の事前ビルド済みパッケージ（`libcodec2-1.2.0`。ファイル名と SHA-256 を固定）から
プラットフォームごとの共有ライブラリ・LGPL ライセンス・ソースの案内を取り出して 1 つの圧縮ファイルにし、
ワークフロー `build-codec2.yml` がそれを `codec2-bundle` リリースへ公開する（コンパイルは不要で、Linux の 1 ジョブで 3 プラットフォーム分）。
`ci.yml` の 3 つのビルドがそれをダウンロードして `codec2-bundle/` に置き、`scripts/fbsat59.spec` が PyInstaller のルート
（`_MEIPASS`）へ同梱する（ライセンスは `licenses/codec2/`）。`comms/voice/codec2.py` は `_MEIPASS` を探す。ソース実行の Windows
は `scripts/bootstrap_natives.py` の `codec2` コンポーネントが `user_data_dir/codec2/` に置く。リリースがまだ無くてもビルドは通る
（警告のみで、その版では音声化できない）。

**日本語化（2026-10-12）**: タブ・メニューの文字列は `locale/ja/LC_MESSAGES/fbsat59.po` に訳を追加した（メニュー名は「デジタル音声」）。
`msgmerge` で fuzzy になっていた他機能の 4 件（IQ 飽和メッセージ・AX.25 ボーレートのツールチップ 2 件・フレーム選択の案内）も訳を直した。

**未対応・今後**: BBS へのアップリンク（200 bps FSK）、テレメトリー（type 1〜5 など）、200 bps の下り、type 15（BBS 内容）の表示。

#### SSDV の受信済みパケットの保存と、複数パスの合成（2026-10-16）

HADES-SA の SSDV は 1 回のパスで全パケットを受信するのが難しい（後半は弱信号で落ちる）ため、**SSDV の 3 モード
（AX.25・CCSDS BPSK 9k6・2FSK 800bps）すべてで、受信した正しいパケットをデータベースに保存し、後のパスの分と合わせて 1 枚の画像にする**。

- **保存先**: `comms/sstv/packet_store.py` の `SsdvPacketStore`（テーブル `ssdv_groups`＝1 枚の画像、`ssdv_packets`＝パケット。
  アプリを閉じても残る）。画像は「衛星 × 形式（標準 `std`／CCSDS DSLWP `dslwp`）× 画像 ID × 幅・高さ」で 1 つのグループ。
  同じグループに同じ番号で**中身の違う**パケットが来たら、画像 ID が使い回された別の画像と見て新しいグループを作る
  （HADES-SA は約 3 日で新しい画像になり、ID は 0〜255 で再び現れる）。
- **正しいパケットだけを保存**: `validate_packet()` は CRC-32 が合うパケット、または Reed-Solomon で直して CRC-32 が合うように
  なったパケットだけを通す（ビット誤りのあるパケットが良いパケットを上書きしない）。Reed-Solomon は自前の
  `comms/sstv/rs_ssdv.py`（RS(255,223)、CCSDS。既約多項式 0x187・第一根 112・原始元 α^11・パリティ 32。実際の HADES-SA の
  パケットのパリティで確認。短縮パケットは前を 0 で埋める。消失つき復号もできる）。FEC の無い 0x67 は直せない。
  2026-10-12 の実録音では、保存できたのは 20 パケット（CRC が合ったもの 12 ＋ Reed-Solomon で直したもの 8。残りは誤りが多すぎて捨てた）。
- **デコーダーは常に保存済みの 1 枚分を持つ**（`SstvTab._store_and_feed()`）。パケットが別のグループに属すると、デコーダーを
  リセットして保存済みの全パケットを読み直す（`SsdvDecoder.load_packets()`）ので、前のパスの分が最初から入る。モードを切り替えても、
  アプリを再起動しても、次のパケットで復元される。
- **画面**: 下部の **📚 保存済み画像…**（`ui/ssdv_store_dialog.py`）に、衛星・形式・画像 ID・サイズ・パケット数（最後のパケットを
  受信済みなら「n / 全体」。終端フラグ＝フラグバイトの bit 2 で判定。**この判定は ssdv の出力から推定したもので、実データでの
  確認はまだ**）・最終受信を一覧し、「画像を作成」（保存済みの全パケットから画像を作って履歴へ）と「削除」ができる。**画像を作るとき、「生パケット」タブにも、その画像のパケットを 16 進で、パケット番号順に表示する**（それまでの表示は消える。1 パケット 1 行で、標準 SSDV は `55 66 …` の 256 バイト。ここに貼り付ければ画像を作り直せる。CCSDS（DSLWP）は 218 バイトのパケットで、CCSDS フレームの形ではない）。
- AX.25 の保存先の衛星は、Radio Control で選んだトランスミッターの NORAD ID（不明なら 0）。CCSDS は ASRTU-1（61781）、
  2FSK は HADES-SA（68446）に固定。
- **範囲外**: 保存したパケットから別の衛星の画像を作ることはしない。録音ファイルからの取り込みは、録音を再生すれば
  同じ経路で保存される（専用の取り込み機能は無い）。

**CSV 取込と最下部の行の整理（2026-10-18）**: SSTV / SSDV タブの最下部の行から、状態メッセージの枠（狭くて読めない）と
「PNGを保存」（上部の「PNGを自動保存」で足りる）を削除し、ボタンを左端に詰めた。並びは「保存済み画像…／画像を開く…／MP3録音デコード…／
IQ録音デコード…／**CSV取込…**／クリア」。状態メッセージ（`_status_label`）はコードからの報告先として残すが画面には出さず
（`_StatusSink`）、警告・エラー（先頭が ⚠）だけをメインウィンドウのステータスバーへ 10 秒表示する。
**CSV 取込**（`comms/sstv/csv_import.py`）: SatNOGS DB の衛星ページからダウンロードしたフレームの CSV
（1 行 `日時|フレームの16進||観測局`）から、他局が受信した SSDV パケットを取り出し、保存済み画像に追加する。
HADES-SA の 251 バイトのフレーム（type 10 / address 3）は `55 66 BF 35 FB` を前置して標準パケットに戻し、223 バイトの
CCSDS フレームは ASRTU-1（DSLWP 形式）、それ以外は `55 66` を探して標準パケットとして扱い（衛星は選択中のもの）、
CRC-32 または Reed-Solomon 修復で正しいものだけを採用。**古い順に入れる**（CSV は新しい順だが、同じ画像 ID の撮り直しを
時間順に版へ分けるため）。バックグラウンドのスレッドで読み、完了後に保存済み画像の一覧を開く。実データ（HADES-SA の 1 週間・
4,776 フレーム）では、画像 16・32・48 が完成、64 は途中（18/45）。

**画像が自動保存されなかった不具合の修正と、右クリックでの手動保存（2026-10-18）**: 自動保存のファイル名に、選択中のトランスミッター
の名前を使っており、HADES-SA の「Mode V/U - 200 bps UP, … SSDV, Codec 2, BBS」のように **`/` を含む名前だと、存在しないフォルダへの
保存になって失敗**していた（Qt の `QImage.save()` は失敗しても例外を出さず `False` を返すだけで、誰も戻り値を見ていなかった）。
修正: `SstvTab._safe_name()` が使えない文字（`\ / : * ? " < > |` と改行・タブ）を「-」に置き換え、保存に失敗したら
「⚠ 画像を保存できませんでした」をステータスバーに出す。「保存済み画像…」から作った画像は、選択中のトランスミッターではなく
**衛星名と画像 ID（例: `HADES-SA (68446) image 48`）**で名付ける。メインの画像と受信画像のサムネイルを**右クリック→「名前を付けて保存…」**で
手動保存できる（保存先は画像の保存フォルダが最初に開く）。保存は `_persist_to_db()` が行い、**「PNGを自動保存」のチェックを外すとファイルを書かない**
（SQLite の `sstv_log` には、`file_path` を空にして記録する）。チェック ON のときは 1 回だけ書く（以前は、チェックに関係なく保存し、ON のときは同じ名前に二度書いていた）。

#### SSTV デコーダーの作り直しと起動バグの修正（2026-09-24）

**判明したこと（それまで SSTV タブは実質的に動いていなかった）**:

1. **起動バグ**: タブを開くと「SSTV」と表示されるのに、デコーダーは**起動していなかった**（`_start_decoder()` は
   モードを切り替えたときだけ呼ばれ、SDR/無線機の接続でも、デコーダーが無いと音声を接続しなかった）。
   「SSDV」に切り替えて「SSTV」に戻して初めて動いた。今はタブを開いた時点で起動する。
2. **サンプルレートの取り違え**: SDR の音声は 48 kHz（`sdr.demodulator.AUDIO_RATE`）なのに、デコーダーは常に
   44.1 kHz として処理していた（全ての周波数・時間が 8.8% ずれ、何もデコードできない）。今は入力源に合わせる
   （SDR 48 kHz / サウンドカード 44.1 kHz。入力が変わると `set_sample_rate()` で再設定）。
3. **デコーダー自体が動くはずのない実装だった**: 音声を 4 秒ごとの塊に分けて塊ごとに画像を最初から作り直す
   （Robot36 は 1 枚 36 秒なので画像が完成しない）／PD120 のクロマの長さ（121.6 ms のところ 60.8 ms）と順序（R-Y→B-Y）が
   誤り／Robot36 のクロマ合成が誤り／VIS 検出も傾き補正も無し。**実信号でも合成信号でも動作確認されたことが
   一度もなかった**。ドキュメントの「pySSTV ラッパー」は事実誤認（pySSTV は**エンコーダーのみ**でデコーダーは無い。
   アプリには使えないが、**独立した基準信号の生成**に最適なので検証に使った）。

**新しいデコーダー**（`comms/sstv/decoder.py`、Robot36 / PD120）:

- ストリーミング（任意サイズのチャンクを受け、1 行ずつ画像を育てる）。周波数は 1700 Hz へ混合→FIR ローパス
  （1000 Hz）→FM 弁別（フィルタ状態を持ち越すのでチャンク境界が見えない）。ローパスは狭いほど雑音に強い
  （12 dB で 1300 Hz より誤差 25% 減、2200 Hz より 40% 減）が、無雑音での鮮鋭さはわずかに落ちる。
- 開始: **VIS ヘッダー**（リーダー 1900 Hz 300 ms／ブレーク／リーダー／開始ビット／7 ビット＋偶数パリティ／
  停止ビット）でモードを判定。VIS を取り逃した場合（弱信号・画像の途中から始まる録音）は、**1 行周期で
  等間隔に並ぶ同期パルス 5 本**で開始する。
- 各行: 同期パルス（1200 Hz）を予測位置の近くで探して**行ごとに再同期**（サウンドカードのクロック誤差による
  傾きを補正。±1000 ppm で確認）。ピクセルは**各ピクセル区間の平均周波数**（1 点サンプリングより雑音に強い）。
  **同期の位置は「終わりの端」から出す**: 立ち上がりの端は前の行の末尾の周波数（1500〜2300 Hz）次第でしきい値の
  横切りが遅れ、画像が約 2 ピクセル左にずれていた（終わりの端は 1200→1500 Hz の中点で偏らない）。
- 色: JFIF YCbCr（pySSTV と同じ）。Robot36 は偶数行 R-Y・奇数行 B-Y（2 行で 1 組）、PD120 は Y・R-Y・B-Y・Y。
- 終了: 最終行／同期が約 6 秒連続で無い（信号消失。ゴミ行は黒く消して、届いた分を画像として出す。2026-10-12 に
  「8 行連続」から時間ベースへ変更、下記「実衛星信号での検証」参照）／`stop()`。
  5 行未満は画像として出さない。

**検証**（`tests/test_sstv_decoder.py`、pySSTV の音声で 29 項目）: Robot36・PD120 × 44.1/48 kHz で 1 枚・正しい
モード・サイズ・PSNR（原画像比 Robot36 約 29 dB／PD120 約 34 dB。色の解像度が半分のため 30 dB 台が上限）、位置ずれ
なし、チャンクサイズ非依存（1000〜1,000,000）、雑音 12 dB でも復元、クロック誤差 ±0.1%、40 Hz の同調ずれ、
ヘッダー前の雑音、2 枚連続、VIS なし（行 30 から始まる録音）、途中で終わる/信号が消える、無音・雑音のみで誤検出なし、
サンプルレートの取り違え。**実際の衛星・ISS の SSTV 信号での検証はまだ**（録音が無い）。

#### 実衛星信号（UmKA-1）での検証と弱信号対応（2026-10-12）

**初の実信号**: 2026-10-11 21:22 JST の UmKA-1（NORAD 57172、437.625 MHz、Robot36「Happy International Space Week!」、
約 37 秒）の IQ 録音（SDR は Autotrack でドップラー補正済み）。VIS・同期・Robot36 の行タイミング・色の復元は実信号で
**そのまま動いた**（同期位置は ±0.1 ms で安定）。ただし**画像の上約 35% で止まっていた**。

**原因**: 信号が途中（約 13 秒後）で 1〜2 秒フェードし、同期パルスが 8 行連続で見えなくなった。旧実装はそこで
「信号消失」と判断して画像を打ち切った（以降は VIS が無いので 5 本の同期列で別画像として再開し、これも同様に切れた）。
送信側の行クロックは非常に安定している（同期の誤差 ±0.1 ms）ので、**同期が見えない行も予測位置で描いて待てば
フェード明けにそのまま続きが描ける**。オフラインで全体同期（150 ms 周期の直線フィット）して復調すると、同じ録音から
230 行すべてが復元できた。

**修正**（`decoder.py`、テスト 2 件追加）:
- **打ち切りを時間ベースに**: `_MAX_MISSED_SYNC_S = 6.0`（Robot36 は 40 行、PD120 は 12 行。旧: 一律 8 行）。本当の
  信号消失ならこの後に打ち切り、ゴミ行は従来通り黒く消して届いた分を残す。
- **弱信号用の補助同期検出**（`_locate_sync_weak`）: しきい値探索（1200±150 Hz が同期長の半分以上）が外れた行で、
  「同期長の平均周波数が最も低い位置」を探し、1400 Hz 未満かつ予測位置から 4 ms 以内なら採用。
- **クリックノイズ対策**: FM 受信機がしきい値付近のときのノイズは短い強いスパイク（クリック）。ローパスはこれを
  数サンプルに塗り広げるので、**ローパスの前に 5 点メディアンフィルタ**（44.1/48 kHz のみ。25 kHz 未満は音を鈍らせるので無効）
  を掛け、周波数推定値を **1000〜2500 Hz にクリップ**（1 つのスパイクが画素や同期パルスの平均を壊さない）。
  実録音で下半分の色ノイズが明らかに減った。

**画質の追加改善（同日・第2段）**: 上の修正で画像は最後まで出るようになったが、下半分のノイズが「オフライン復調」
（IQ から 6 kHz 帯域・音声メディアン・バンドパス＋ヒルベルト・周波数メディアン・全体同期フィット）より明らかに荒かった。
差の要因を 1 つずつ入れて、オフライン版との差（下半分の平均絶対差 49→26）と目視で確認した:
- **ライン位置を直線フィットで決める**（`_fitted_sync`）: 直近 40 本の同期位置への直線（傾き＝クロック誤差も含む）上に
  **全ライン**を置く。ノイズ中で拾った同期 1 本は 1〜2 ピクセルずれるため、弱い区間で行がギザギザにずれていた
  （これが横方向の「筋」の正体）。フィットから 2 ms 超ずれた「同期」はノイズとして捨てる。フィットが成立するまで
  （8 本・10 行）は従来どおり各行の同期を使う。
- **ノイズに応じた平滑**: 同期パルスは平坦な 1200 Hz なので、その中央値絶対偏差（MAD）が行ごとのノイズ指標になる
  （実録音: きれいな区間 約 55 Hz、荒れた区間 100〜350 Hz）。移動平均した値が 70 Hz を超えた分に比例して、
  画素平均の前に周波数推定値へ**メディアンフィルタ**を掛ける（`_median_ms`: 超過 1 Hz あたり 0.02 ms、最大 1.5 ms）。
  きれいな信号は平滑ゼロなので鮮鋭さは変わらない（pySSTV の PSNR テストはそのまま通る）。固定の強い平滑だと
  上半分の文字までぼやけるため、適応式にした。
- **色（クロマ）の縮小**: ノイズが大きい行では色差がランダムな色相のノイズになる。`1/(1+(超過/150 Hz)²)`（下限 0.3）で
  クロマを中立側へ縮める（`_chroma_gain`）。オフライン版も色差を 0.7〜0.9 倍にしていた。
- **画素平均を信号パワーで重み付け**（`_FreqBuffer` に重みチャンネル追加）: 周波数推定が意味を持たない小振幅区間の寄与を下げる。
  効果は小さい。

**検証の限界**: 白色ガウスノイズや合成クリックノイズ（pySSTV 音声＋ノイズ）では、この第2段の前後でほとんど差が出ない
（MAE 同等）。**効果が出るのは実信号（フェード＋クリック＋SNR 変動）**で、UmKA-1 の録音との比較（目視）でしか測れなかった。
回帰テストは「ノイズに応じて平滑・色抑制が単調に強まる」「ノイズ下でも垂直エッジが曲がらない」を守る程度。

**ハマりどころ（→ 次項で解決）**: ライブ受信では SDR パイプラインの FM 復調音声（48 kHz）が入力で、IQ から別経路で作った
検証用音声とは雑音特性が違った。実際にユーザーのアプリで同録音を再生した画像は、上半分は読めるが下半分が緑のノイズだった。

**検証**: `tests/test_sstv_decoder.py` に「途中の 3 秒フェードをまたいで最後まで描く」「クリックノイズ付き弱信号でも
復元」を追加（修正前のコードでは両方失敗することを確認）。

#### 画像先頭の傾き（SPUTNIX の文字が左に傾く）の修正（2026-10-12）

UmKA-1 の画像を専用 FM 復調で再生したところ、先頭の約 40 ラインだけ文字が左に傾いた（オフライン復調は傾かない）。
**原因**: この送信は **VIS 停止ビット（1200 Hz）の直後の最初の同期パルスが乱れており**、デコーダーが停止ビットを「ライン 0 の同期」と
取り違えた（本来より約 8.4 ms 早い）。続くライン 1 も約 +8.9 ms ずれて検出された。この 2 点が同期位置の履歴（直近 40 本）に入り、
**直線フィット**（直前の「画質の追加改善」で導入）を歪めた。外れ値が履歴から押し出される 40 ラインの間だけ傾きが残った。

**修正**（`decoder.py`）:
- `_fitted_sync`: **外れ値に強いフィット**に変更。中央値で初期直線（傾き＝行間隔の中央値）を決め、1 ms を超えて離れた点を除いて
  最小二乗で再フィット（最低 6 点）。数点の外れ値では動かない。
- フィットが成立する前（最初の 8 本・10 行）は、見つけた同期が**予測位置から 3 ms 以内**のときだけ採用し、遠いもの（停止ビット等）は
  予測位置（VIS 由来）を使う。デッドロック防止のため、遠い検出も履歴には入れ、フィットが成立すれば多数派から外れ値として落とす。
- 回帰テスト: 外れ値 2 点を含む同期履歴でフィットが本来のラインに乗る（旧実装では 1 ms 近くずれて失敗）／点が足りない間はフィットしない。

**教訓**: 送信ソフトによって VIS 停止ビット直後の最初のラインは信用できない。pySSTV の合成音声（理想的な VIS・同期）では現れず、
実信号でしか出なかった。

#### SSTV 専用の SDR FM 復調（2026-10-12・`comms/sstv/sdr_demod.py`）

**原因**: 同じ録音を実際のパイプライン（`sdr.demodulator.Demodulator`、NFM）に通すと、ユーザーのアプリの画像（下半分が緑のノイズ）が
**そのまま再現**した。デコーダーではなく**入力の FM 音声**が悪かった。NFM 復調経路は音声（ボイス）向けで、SSTV には不利:
- **IF フィルタが緩い**: 63 タップ FIR・カットオフ 9 kHz を 250 kS/s で作る → 遷移帯域が十数 kHz。帯域外ノイズが
  弁別器に入り、FM がしきい値付近のときのクリックノイズは IF 帯域が広いほど増える。
- **75 µs デエンファシスが常にかかる**: 2 kHz 付近のトーン（明るい画素）が減衰し SNR が落ちる。
- 出力を ±1 にクリップ。

**切り分け**（実録音 UmKA-1 を各条件で復調→デコード。オフライン復調との下半分の平均絶対差、小さいほど良い）:
9 kHz・63 タップ・デエンファシス有 = 55.8（現行）／同・無 = 46.8／7 kHz・255 タップ・無 = 32.3／**6 kHz・301 タップ・無 = 26.7**／
6 kHz・301 タップ・有 = 35.4。IF 帯域を絞って鋭くするのが最大の効果、デエンファシス無しがその次。

**対応**: `SstvSdrDemod`（QThread）が `CwSdrDemod` と同じ構成で、パイプラインの**生 I/Q**（ドップラー・オフセット補正済み）を
`pipeline.subscribe()` し、専用チェーンで復調する。SSTV タブ（`_attach_sdr_demod`）はパイプラインの `audio_ready` の代わりにこれを使う。
他の消費者（SDR Control の聴取・APRS・FT4・CW）と通常の NFM 復調は**変更なし**。
- チェーン: （SDR が速い場合のみ ~200 kS/s へ軽く間引き）→ **301 タップ IF ローパス 6 kHz**（Carson 則: 衛星 SSTV の ±3 kHz 偏移＋
  2.3 kHz 音声 ≒ ±5.3 kHz）→ ~50 kS/s へ間引き → 位相弁別器。デエンファシス・AGC・クリップなし（デコーダーは周波数しか見ない）。
- **出力レートは SDR レート次第**（250 kS/s → 50 kHz、1.024 MS/s → 51.2 kHz、2.4 MS/s → 50 kHz）。`output_rate_for()` で決まり、
  タブがデコーダーに伝える（従来の「SDR 音声は常に 48 kHz」は SSTV タブでは成り立たない）。デコーダーのクリック除去メディアンは
  25 kHz 以上でのみ有効なので、50 kHz 前後を保つ。
- デコーダーは `DirectConnection` で復調スレッド上で回す（GUI スレッドにチャンクを流さない）。SDR Control の Unmute 不要
  （従来 `request_audio` で復調を起こしていた件も不要になった）。
- 負荷: 250 kS/s で実時間の約 2%（50 秒分の IQ を 1.2 秒）。
- **検証**: 実録音を `SdrFileDevice` → `SDRPipeline` → 購読の**実際の経路**で再生し、取りこぼしゼロで下半分も読める画像
  （目視。オフライン復調と同等）。新規 `tests/test_sstv_sdr_demod.py`（レート・ブロック長非依存・トーン復元・FM 変調した画像の復元）
  と、`test_sstv_tab.py` の SDR 経路テストを新設計に更新。

**未確認**: 実ライブ受信（アンテナ直結）での効果。音声の聴取（SDR Control）は従来のままなので、SSTV 受信中にスピーカーから聞こえる
音は以前と同じ品質。

#### 弱信号の周期検出による開始（2026-12-20・`decoder._find_periodic_start`）

**症状**: UmKA-1 の 2026-12-20 の IQ 録音（約37秒の Robot36）がデコードできなかった。FM 復調後の音声は約 1950 Hz の
ほぼ一定のトーンで、VIS ヘッダーも単独の同期パルスも雑音に埋もれていた（周波数推定の雑音が ±300 Hz 程度）。
従来の開始検出（VIS、または 5 本の等間隔の同期列）はどちらもきれいなパルスを要求するため、画像が始まらなかった。

**原因の確認**: 音声周波数を 150.02 ms 周期で畳み込む（折り返して平均する）と、同期パルスの落ち込み（深さ 300 Hz 前後）が
はっきり出る。1 行ごとには見えなくても、数十行を足し合わせれば雑音から浮く。

**実装**: VIS・同期列が見つからないとき、直近 10 秒の周波数推定値を 0.5 ms ビンにして、公称行周期 ±0.4 % の範囲で
周期を探しながら折り返し、同期幅の移動平均の最小（落ち込み）を探す。落ち込みの深さが 150 Hz 以上、折り返しプロファイルの
頑健な標準偏差の 10 倍以上、かつその区間の平均周波数が 1550 Hz 未満のとき採用する。1 秒ごとに実行。
- 信号が始まった行からだけ画像を始める（窓の頭の雑音行は使わない）。窓内に 45 行以上の信号が溜まるまで待つ
  （短い区間で測った周期は 240 行には不正確なため）。
- この開始の画像は、測定した行周期の時計に行を載せ、各行で ±3 ms の最小平均位置を記録して直線フィットで補正する。
  単独のパルス検出には頼らない。
- 打ち切りは「直近 30 行の平均の落ち込みが、見つけたときの 25 %（下限 50 Hz）を下回る」とき（4.5 秒のフェードは耐える）。
- VIS が無いので画像の上端は分からない（既存の同期列フォールバックと同じく、最初のパルスを 0 行目にする）。

**検証**: pySSTV の合成音声（VIS 以降を切り出し）に雑音を加え、-8 dB の音声 SNR で周期検出が開始し画像が正しい位置に出ること、
FM 変調＋雑音（SstvFmDemod 経由）で従来の開始が失敗する雑音でも出ることを確認。-10 dB では検出されない。
一定トーンは画像にならない（回帰テスト）。**実録音（12/20）では行ロックは取れたが、画素の雑音が大きく絵はまだ判読できない**
（行ごとの SNR 自体が不足）。判読できる画像にするには別途、縦方向の平滑など弱信号向けの画素処理が要る。

#### SSTV/SSDV タブから IQ 録音を直接デコード（2026-10-12・`📂 Decode IQ Recording…`）

従来、IQ 録音（`.iq.wav`）から画像を出すには SDR Control タブの「📂 Open…」で録音を開く必要があった。タブ下部に
**`📂 Decode IQ Recording…`** を追加（`_on_decode_iq`）。押すと **SDR Control の Open… と同じ処理**
（`SdrControlWidget.open_recording()` ＝ `_on_open_clicked()` の公開ラッパー）を呼ぶ: ファイル選択（既定 `~/iq_recordings`）→
リプレイ SDR として Rig スロットに読み込み実時間で再生 → **録音全体のスペクトログラム（フローグラフ）が開き、クリックした位置から
再生できる**。SSTV タブは通常の SDR 接続と同じく `sdr_connected` で拾って画像をデコードする（専用 FM 復調経由）。
- 既存の `📂 Decode Recording…` は **`📂 Decode MP3 Recording…`**（ja: `MP3録音デコード…`）に改名（MP3/WAV 音声用であることを明確化。
  内部属性 `_decode_file_btn` は不変）。ダイアログ見出し「Decode Recording」は据え置き。
- SDR Control が無い場合（通常は無い）は情報ダイアログ。
- **高速デコードの進行表示（2026-12-11）**: タブ上部の「?」の右に、進行率とフレーム数（`Fast decode: 42% — 3 frame(s)`）、
  完了（`Decoded … s of recording in … s — n frame(s)`）、失敗を表示する（`_decode_progress_label` /
  `_show_decode_progress()`。文言は Telemetry タブと同じ）。状態行 `_status_label`（`_StatusSink`）は非表示のままで、
  それまで進行状況は画面のどこにも出ていなかった。モード切替で消える。通常速度（実時間再生）では表示しない。

#### SSTV/SSDV タブの SatNOGS アップロード（2026-12-11）

下端の「📚 Stored Images…」の左に `SatNOGS Upload: ON/OFF`（`_btn_satnogs_toggle`）。アナログ SSTV モードには送るフレームがないので隠し、SSDV の各モードでだけ表示する。画像区域の「生パケット」サブタブも同じ。
設定は Telemetry タブと**共通**
（`satnogs_upload_settings`。API キーは Telemetry タブの API ボタンで入力）で、両タブは `showEvent` で表示を同期する。
- 受信したフレームを全部送る（SSDV でないフレームも）: AX.25 はフレーム全体、gr-satellites は KISS の生フレーム、
  2FSK は CRC／RS で正しい SSDV パケットの `A3` 以降の 251 バイト（SatNOGS の他局と同じ形。当初は 256 バイトのまま
  送っていて、CSV の照合で修正した）、ERMINAZ-2 は 223 バイトの TM フレーム。
- 送らないもの: HEX 貼り付け・CSV 取込・保存済み画像・MP3 デコード（アナログ SSTV）、開始時刻がファイル名にない録音。
- 高速デコードの時刻は「録音の開始時刻＋録音内の位置」。そのため `FskSsdvFileDecoder.packet_found` と
  `ErminazFileDecoder.frame_found` に秒数の引数を追加した（`FskSsdvPacket.time_s`）。
- 同じフレームを 10 秒以内の時刻で再度受けた場合は送らない（同じ録音の再デコード。アプリ起動中のみ記憶）。
  Telemetry タブとの間の重複排除はしていない（両タブで同じ AX.25 受信を動かすと二重に送る）。

#### タブ UI 設計

```
┌─ SSTV / SSDV ──────────────────────────────────────── × ┐
│ Mode: [SSTV ▼]  Input: SDR (HackRF One)  [● REC] [Stop] │
├───────────────────────────────────────┬──────────────────┤
│  受信画像（プログレッシブ表示）         │  受信履歴        │
│  1行ずつリアルタイムで描画             │  サムネイル一覧  │
│                                       │  （クリックで    │
│                                       │   拡大表示）     │
├───────────────────────────────────────┴──────────────────┤
│  [💾 Save PNG]  [🗑 Clear]  [📂 Decode Recording…]  受信: 14:23 UTC / ISS │
└──────────────────────────────────────────────────────────┘
```

- **プログレッシブ表示**: 受信中に画像が上から1行ずつ描画される（SSTV の特性）
- **受信履歴**: セッション中に受信した画像をサムネイルで保持
- **PNG 保存**: 手動ボタン。ファイル名は `SSTV_{衛星名}_{受信時刻UTC}.png`
- **自動保存オプション**: Settings で ON/OFF（デフォルト ON）
- Mode ドロップダウン: `SSTV` / `SSDV` — 切り替えで入力パイプラインとデコーダーを変更

#### 対応モード（自前デコーダー）

| SSTV モード | 使用衛星 | 状況 |
|---|---|---|
| Robot36 | ISS（主要イベント） | 対応 |
| PD120 | ISS（一部イベント）・その他 | 対応 |
| Martin M1 / M2 | HF の地上局運用 | **非対応**（衛星では使われないため、作らない判断。以前の文書は対応と書いていたが実装は無かった） |
| Scottie S1 / S2 / DX | HF の地上局運用 | **非対応**（同上） |

#### ssdv ツールの検出・バンドル方針

Direwolf と同様の優先順位で検出（**実装済み・アプリに同梱**。上の「SSDV の受信・「生パケット」/「画像」
サブタブ」の節を参照）:
1. ユーザーインストール版（`user_data_dir("fbsat59")/ssdv/`）
2. システムインストール版（PATH）
3. バンドル版（アプリ同梱）

（かつて計画にあった `Help > SSDV Installation…` ダイアログは、同梱により不要になったため作らない。）

#### データ永続化

```sql
CREATE TABLE sstv_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at  DATETIME NOT NULL,
    norad_sat    INTEGER,
    mode         TEXT NOT NULL,   -- 'Robot36', 'PD120', 'SSDV' etc.
    file_path    TEXT,            -- 保存した PNG のパス
    callsign     TEXT            -- 送信局コールサイン（判明した場合）
);
```

---

### AprsEngine 一本化・Communications タブのライフサイクル修正（2026-07-10）

#### AprsEngine のプロセス全体シングルトン化（コミット `7ca2e68`）

**発覚した問題**: `AprsTab`（`AprsEngine`経由）と`TelemetryTab`のBell 202 AFSKモードが、それぞれ独立に`DirewolfManager`/`AfskDemodulator`を1セットずつ持っていた。両者はコード上一切共有されておらず、CLAUDE.md旧版の「復調器は一つだけ起動しフレームを両方に配信する（pub/subパターン）」という設計メモは実装と食い違っていた。

両タブが同時にRig+サウンドカードモードでDirewolfを起動すると、どちらも`KISSPORT 8001`固定のため2つ目のDirewolfプロセスがポートbindに失敗する可能性が高く、さらに`_AUDIO_OWNER = "APRS/Direwolf"`という文字列がモジュールレベルで両者共通だったため、`AudioDeviceManager`の排他ロックは「同一owner名なら再取得OK」の設計上、論理的に別プロセスなのに同じownerとして扱われてロック取得自体は素通りしていた。加えて`stop()`が参照カウントされておらず、片方のタブを閉じるともう片方がまだ使っていてもDirewolfごと道連れで停止していた。

**修正**: `AprsEngine`（`src/comms/aprs/engine.py`）を`get_aprs_engine(conn)`経由で取得するプロセス全体のシングルトンに変更（`AudioDeviceManager`と同型のパターン）。`start_rig()`/`start_sdr()`/`stop()`/`add_owner()`が`owner`タグ引数を取るref-counting方式になり、`self._owners: set[str]`が空になった時だけ実際にDirewolf/AfskDemodulatorを停止する。`TelemetryTab`は自前の`DirewolfManager`/`AfskDemodulator`を完全に削除し、共有エンジンの`raw_frame_received`/`error_occurred`シグナルを購読するだけに変更。`SstvTab`（SSDVモード）は`raw_frame_received`を購読するだけでowner登録していなかったため、後日別途`add_owner()`経由での参加が必要と判明（後述）。

#### タブ close() が呼ばれず、closeEvent 内の後始末が実行されない不具合（コミット `5fa268e`）

**発覚した問題**: `main_window.py`の`_on_tab_close_requested()`（×ボタン押下時）は`removeTab()` + `widget.deleteLater()`のみを呼んでおり、`MainWindow.closeEvent()`（アプリ終了時）も開いているComms タブに対して`close()`を呼ぶ処理が一切なかった。Qtの`closeEvent()`は`close()`が呼ばれた時にしか発火しない（`deleteLater()`は削除を予約するだけ）ため、**×ボタンでタブを閉じてもアプリを終了しても、各タブの`closeEvent()`（Direwolf/SatDump/gr-satellitesサブプロセスの停止、共有サウンドカードロックの解放）が一度も実行されていなかった**。Communicationsタブは`QTabWidget`の子ウィジェットでありトップレベルウィンドウではないため、Qtがアプリ終了時に自動で`closeEvent()`を発火させる対象にも含まれない。

**修正**: `_on_tab_close_requested()`は`widget.deleteLater()`の前に`widget.close()`を追加。`MainWindow.closeEvent()`は既存の後始末処理の前に、開いている全タブに対して`.close()`を呼ぶループを追加。この2箇所の修正だけで、全Communicationsタブ（APRS・Telemetry・FT4・Q65・SSTV/SSDV・CW Decoder・METEOR/HRPT）の既存`closeEvent()`実装が確実に動くようになった。

#### closeEvent 監査で発覚した派生バグの修正（コミット `e13ed40` / `cc0dcd7` / `9731d05`）

上記修正によって各タブの`closeEvent()`が実際に発火するようになったことで、`closeEvent()`の中身自体に存在した以下の問題も顕在化・修正した。

| 深刻度 | タブ | 問題 | 修正 |
|---|---|---|---|
| クラッシュリスク | METEOR/HRPT | `SatDumpProcess.stop()`が`requestInterruption()`+`terminate()`を送るだけでスレッドの実終了を待たず、`closeEvent()`直後に`close()`+`deleteLater()`が連続実行されるとQThreadが実行中のまま破棄され`QThread: Destroyed while thread is still running`でアプリ全体がアボートしうる | `closeEvent()`が`self._process.wait(3000)`で実終了を待ち、タイムアウトしたら`stop(force=True)`（SIGKILL）で強制終了してから`_reenable_sdr_tab()`/ログウィンドウ破棄に進むよう変更（`satdump.py`に`stop(force: bool)`引数追加） |
| 実害あり（回帰） | SSTV/SSDV | 上記のAprsEngine一本化で導入したref-countingに、SSDVモードが一切参加していなかった（`raw_frame_received`を購読するだけでowner登録なし）。APRSタブとSSTV/SSDVタブを両方開いた状態でAPRSタブだけを閉じると、`engine.stop("aprs")`が最後のownerとして扱われDirewolfが本当に止まり、SSTV/SSDVは開いたままエラー表示もなく受信が止まっていた | `AprsEngine.add_owner(owner)`を新設（開始はしないがpipelineを生かし続けたい受動的な参加者用）。`SstvTab`のSSDV開始/停止で`add_owner("sstv")`/`stop("sstv")`を呼ぶよう修正 |
| 安全上のリスク | FT4 / Q65 | `_TxWorker.run()`/`_transmit_audio()`は`sd.wait()`（送信音声の再生完了、Q65は最大60秒）が返ってから初めてPTT OFFする設計。closeEvent側の待機がFT4は皆無・Q65は`join(timeout=2.0)`（実質意味がない短さ）だったため、送信中にタブ/アプリを閉じるとdaemonスレッドが生き残り、CPythonのインタプリタシャットダウン時にfinally節（PTT OFF）を実行し切る前にスレッドごと打ち切られ、無線機が送信状態のまま制御を失うリスクがあった | 両方の`closeEvent()`で`sd.stop()`により送信を即座に打ち切り（`sd.wait()`がすぐ返る）、短いjoin後もスレッドが終わっていなければ`rig.set_ptt(False)`を直接呼ぶ安全策を追加 |
| 軽微（自己修復） | FT4 / Q65 / APRS | FT4・Q65は`closeEvent()`でSDRパイプラインの`audio_ready`シグナルを明示的にdisconnectしていなかった（CW Decoder/SSTVは切っている）。AprsTabもエンジンへの3本のシグナル接続を明示的に切っていなかった（AprsEngineがシングルトン化しタブより長生きするようになったため、Qtの自動切断＝受信側QObject破棄時に頼るのは望ましくない） | FT4・Q65に`_disconnect_sdr_audio()`を追加（`self._sdr_pipeline`を新規に保持するよう変更）。AprsTabの`closeEvent()`で3本のシグナルを明示的にdisconnect |

**教訓**: `closeEvent()`が実装されていても、実際に呼ばれる経路（`close()`経由か、`deleteLater()`だけで済ませていないか）を確認しないと「後始末コードは書いたが一度も実行されていない」状態になりうる。特にPySide6/Qtでは`deleteLater()`は`closeEvent()`を発火させない。

#### AudioBridge にも同じ問題が実在した — macOS実機crashで発覚・修正（2026-08-02）

APRSタブの×ボタンでアプリ全体がabort()でクラッシュする報告があった。クラッシュログの
`Triggered by Thread: 8 AudioBridge`が手がかり。`DirewolfManager.stop()`（`comms/aprs/direwolf.py`）
は`AudioBridge`（Direwolf stdin/stdout⇔音声デバイスのQThread）の`stop()`（`wait(3000)`）を、
**Direwolfプロセスの`terminate()`より先に**呼んでいた。`AudioBridge.run()`は`proc.stdout.read()`
でブロッキング読み込みしているため、プロセスがまだ生きていると読み込みがすぐ返らず、`wait(3000)`が
タイムアウトしても構わず`self._audio = None`で参照を落とす→スレッドが実際にはまだ動いている状態で
Python参照を失い、上記SatDumpProcessと同じ「QThread: Destroyed while thread is still running」で
abort()。`stop()`内で`self._proc.terminate()`を最初に呼ぶよう順序を入れ替え解決（実機確認済み）。

**教訓**: 同種の不具合は`closeEvent()`側だけでなく`stop()`実装内部の「待機」と「相手側の
ブロッキングI/Oを解除する処理」の順序にも潜みうる。相手（今回はDirewolfプロセス）を先に
終了させないと、待機自体がタイムアウトするまで無意味になる。

---

### APRS 機能設計（v0.2.0 目標）

#### ディレクトリ構成

```
src/
├── comms/
│   ├── __init__.py
│   ├── aprs/
│   │   ├── __init__.py
│   │   ├── engine.py          # APRSEngine — KISS TCP 接続・フレーム送受信
│   │   ├── parser.py          # AX.25 / APRS フレームパーサー（位置・メッセージ）
│   │   ├── afsk_demod.py      # Bell 202 AFSK 復調器（SDR 用純 Python 実装）
│   │   └── direwolf.py        # Direwolf サブプロセス管理
│   └── ft4/                   # 将来
```

#### 全体アーキテクチャ

```
[SDR Connect 時]
SDRPipeline の I/Q → afsk_demod.py（numpy/scipy）→ AX.25 パーサー → APRSEngine

[Rig Connect 時（サウンドカード設定済み）]
sounddevice IN → Direwolf stdin（ADEVICE stdin stdout）
Direwolf stdout → sounddevice OUT（TX 音声）
Direwolf KISS TCP :8001 → APRSEngine
```

#### 入力ソース自動切替ルール

| Rig Control の状態 | APRS 入力ソース | 送信可否 |
|---|---|---|
| SDR Connect のみ | SDR（Python 復調） | 不可（受信専用） |
| Rig Connect のみ（Sound Card 設定済み） | サウンドカード + Direwolf | 可（PTT あり） |
| 両方 Connect | Rig 優先（送信できる方） | 可 |
| どちらも未接続 | — | APRS タブを開かない |

入力ソースは APRS タブ内に「表示のみ」で示す（ユーザーが選択するものではない）。

#### Direwolf 検出・バンドル方針

検出の優先順位:
1. ユーザーインストール版（`Help > Direwolf...` でインストールしたもの）
2. システムインストール版（`which direwolf` / PATH）
3. バンドル版（アプリに同梱）

インストール先（ユーザーインストール版）:
```
Linux:   ~/.local/share/fbsat59/direwolf/
macOS:   ~/Library/Application Support/fbsat59/direwolf/
Windows: %APPDATA%/fbsat59/direwolf/
```

Direwolf は `ADEVICE stdin stdout` モードで起動するため、ALSA / PortAudio への依存なし。
バンドルビルドは CI で各プラットフォーム向けにソースビルドし GitHub Releases にアップロード。

`Help > Direwolf...` ダイアログ:
- 現在使用中の Direwolf パス・バージョンを表示
- 未インストール時はプラットフォーム別インストール支援
  - Linux: `apt install direwolf` コマンドをクリップボードにコピー or `pkexec` 自動実行
  - Windows: GitHub Releases から `.zip` をダウンロード
  - macOS: `brew install direwolf` をターミナルで実行
- 常時: バンドル版を最新版に更新するボタン

**`Download & Install` ボタンの参照先と展開（2026-09-06 修正）**: `_InstallWorker`
（`src/ui/direwolf_dialog.py`）は当初アプリ本体リリース（`releases/latest`）の
アセットから `direwolf-<os>-<arch>.tar.gz` を探していたが、事前ビルド済みバイナリは
専用タグ **`direwolf-bundle`** リリースにしか無い（本体リリースの添付は
`.dmg`/`.exe`/`.AppImage` のみ。`build-direwolf.yml` 参照）ため、macOS/Linux では
必ず "No bundled Direwolf package found" で失敗していた。参照先を
`releases/tags/direwolf-bundle` に変更。加えて macOS/Linux の tarball は全体が
単一の `direwolf-flat/` ディレクトリで包まれている（`tar -C /tmp direwolf-flat`）
のに対し `tar.extractall(dest_dir)` はそれを剥がさないため、バイナリが
`<user_dir>/direwolf/direwolf-flat/direwolf` に置かれ `find_direwolf()`
（`<user_dir>/direwolf/direwolf` を見る）が検出できなかった。staging ディレクトリへ
展開してから「単一トップレベルディレクトリならその中身を、そうでなければ全体を」
`dest_dir` へフラット移動する方式に変更（Windows zip はトップレベルディレクトリ無し
なので後者の分岐でそのまま通る）。

**macOS: GUI 起動時の PATH に Homebrew/MacPorts が入らない問題（2026-09-06 修正）**:
Finder や `.app` ラッパー（`run.command` のような非ログインシェル経由を含む）から
起動されたアプリは、`/opt/homebrew/bin` 等を欠いた最小 PATH を継承する。この状態では
`brew install direwolf` 済みでも `find_direwolf()` の `shutil.which("direwolf")` が
None を返し「未インストール」と表示される（rigctld・satdump など他の外部コマンドも
同様）。`src/main.py` の起動処理冒頭で、macOS では実在する
`/opt/homebrew/{bin,sbin}` `/usr/local/{bin,sbin}` `/opt/local/{bin,sbin}` を
`os.environ["PATH"]` の先頭に追加する（frozen/ソース両方で実行。対話シェルの
PATH 優先順位に合わせて prepend）。

#### PTT 制御（Direwolf 使用時）

Direwolf の PTT は `NONE` に設定し、アプリ側が Hamlib CAT 経由で制御する。

```
送信直前: Doppler 補正済み UL 周波数を確定・CAT でリグにセット
PTT ON:  RigController.set_ptt(True)（CAT コマンド）
         Direwolf が音声送出（約 0.3〜0.5 秒）
PTT OFF: RigController.set_ptt(False)
         Doppler 補正ループを再開
```

送信中（約 0.5 秒）のドップラー変化は 5〜10 Hz 程度で無視できるため、
送信中は Doppler 補正ループを停止し、周波数変更を禁止する。

シリアル RTS/DTR による PTT は将来の後付けオプションとして保留。

#### SDR 純 Python 復調パイプライン（受信専用・2026-09-13 に廃止・Direwolf経由方式へ全面置換）

**この節はv0.2.0時点の当初設計であり、現在は採用していない。** 当初はBell 202 AFSK
（1200 baud）をnumpy + scipyで自前実装（このバンドパス＋mark/space電力比較という設計
方針自体は最終的に`afsk_demod.py`の`_process()`にほぼそのまま実装された）していたが、
実信号で最後まで安定デコードできず、2026-09-13に**SDR側もDirewolf本家のMODEM 1200
デコーダーに任せる方式**へ全面的に置き換えた。経緯・診断の全過程は後述
「1200bps SDR単体経路（`AfskDemodulator`）の実装不備の発見・修正」以下の一連の節、
最終的な解決は「1200bpsもDirewolf経由方式へ全面移行（2026-09-13、実受信で解決確認済み）」
節を参照。`afsk_demod.py`自体は削除済み。

```
（旧設計・現在は不使用）
SDRPipeline の I/Q（~48kHz にデシメーション）
    → バンドパスフィルタ（900〜2500 Hz、SOS 形式）
    → mark/space 電力比較（ゴートツェルフィルタ or Hilbert 変換）
    → ビットスライサー（1200 baud クロック同期）
    → HDLC フレーム同期・フラグ検出
    → AX.25 フレームデコード
    → APRS パーサー（位置・メッセージ・テレメトリー）
```

#### APRS タブ UI 設計

**タブの開閉:**
- `Communications > APRS` クリックで開く（非常駐）
- タブ右上の × ボタンでクローズ
- クローズ時: Direwolf 停止・KISS TCP 切断・SDR 復調停止（Rig/SDR 接続は維持）
- Rig/SDR どちらも未接続の場合はクローズ状態を維持（タブを開かない）
- 常駐タブ（Dashboard 等）は × を非表示にする（`tabBar().setTabButton(index, position, None)`）

**レイアウト:**
```
┌─ APRS ──────────────────────────────────────────────────── × ┐
│ Callsign: [JF9SOM  ] SSID: [-9▼] Via: [ARISS          ]      │
│ Input: SDR (HackRF One)  ← 自動検出・表示のみ                  │
├──────────────────────────────────────────────────────────────┤
│ 受信ログ（タイムスタンプ / コールサイン / 内容）                  │
│  14:23:01  JA1XYZ > APRS,ARISS*: Hello from Tokyo            │
│  14:22:45  W1ABC  > APRS,ARISS*: [位置情報あり → 地図ピン]     │
├──────────────────────────────────────────────────────────────┤
│ To: [JA1XYZ      ]  Message: [                    ]  [Send]  │
│ （Send は Rig Connect 時のみ有効・SDR 受信専用時はグレーアウト） │
└──────────────────────────────────────────────────────────────┘
```

**設定の保存:** コールサイン・SSID・Via パスは `app_settings` に保存（再起動後も維持）。

#### 位置付きパケットの地図表示（右クリック → Google Maps）

位置情報を含む APRS パケットを受信ログで右クリックすると「Open in Google Maps」が出る。
選ぶと `open_map_url(str)` シグナル経由で `MainWindow._open_url_app_mode()` が
アプリモードブラウザの別ウィンドウで Google Maps を開く（ピン + ズーム15）。

- **世界地図タブへの局ピン表示は 2026-09-08 に撤去**（上の「メニュー: Communications > APRS」
  セクション参照）。地上系トラフィックでは全局が近接し判別できないため
- 受信行は `QListWidgetItem.setData(UserRole, (lat, lon))` で座標を保持。DB に永続化される
  のは双方向 QSO 確定行のみ（`log=True`）なので、起動時に読み戻す履歴行は大半が座標なし＝
  メニューに項目が出ない（想定内）

#### データ永続化

既存の SQLite DB に `aprs_log` テーブルを追加:

```sql
CREATE TABLE aprs_log (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at  DATETIME NOT NULL,
    callsign     TEXT NOT NULL,
    via          TEXT,
    latitude_deg REAL,
    longitude_deg REAL,
    comment      TEXT,
    raw_frame    TEXT,
    norad_sat    INTEGER   -- パス中に受信した衛星の NORAD ID（任意）
);
```

#### Rig Settings — Sound Card タブ（第4タブ）

既存の Rig Settings ダイアログに Sound Card タブを追加する。
APRS だけでなく将来の FT4・SSTV 等でも共用する音声 I/O 設定。

| 設定項目 | 内容 |
|---|---|
| 入力デバイス | sounddevice で列挙したデバイス一覧から選択 |
| 出力デバイス | 同上 |
| サンプルレート | 48000 Hz 固定（Direwolf デフォルト） |
| テストボタン | ループバックテストで設定確認 |

Sound Card タブが未設定の場合、Rig Connect 時も Direwolf を起動しない。
（APRS タブの Input 欄に「Sound Card not configured」と表示）

#### ADIF ログ出力

送受信した全 QSO を ADIF（.adi）形式でエクスポートできる。

**保存タイミング**: 送受信のたびに SQLite `aprs_log` テーブルにリアルタイム保存。
.adi ファイルへの書き出しはエクスポートボタン押下時のみ。

**ADIF フィールド:**

| フィールド | 内容 |
|---|---|
| `CALL` | 相手コールサイン |
| `QSO_DATE` | 日付（YYYYMMDD UTC） |
| `TIME_ON` | 時刻（HHMMSS UTC） |
| `BAND` | 使用バンド（例: 2m） |
| `MODE` | APRS |
| `FREQ` | 使用周波数（MHz、Radio Control のトランスポンダーから取得） |
| `COMMENT` | メッセージ内容 |
| `SAT_NAME` | 衛星名（ISS 等） |
| `PROP_MODE` | `SAT`（衛星経由を示す ADIF 標準値） |
| `MY_GRIDSQUARE` | 自局グリッドロケーター |
| `GRIDSQUARE` | 相手局グリッドロケーター（位置情報があれば） |

**エクスポートボタン**: タブ下部に配置。保存済み QSO 件数を隣に表示。
ファイル名は `aprs_log_YYYYMMDD.adi` で保存ダイアログを表示する。

---

### AX.25 9600bps G3RUH 対応（2026-07-10 実装）

#### 背景

DirewolfのMODEM設定が`MODEM 1200`（Bell 202 AFSK）に固定されていたため、9600bps G3RUHを使う衛星デジピータの受信・送信は、ハードウェア（無線機のDATA端子を叩く外付けサウンドカード等）を揃えても不可能だった。Direwolf自体は9600bps G3RUHのソフトウェアデコード機能を元々内蔵しているため、必要だったのはFBSAT59側からDirewolfへの設定伝達と、baudレート選択UIの追加のみだった。

#### 経路1: Rig + サウンドカード経由（コミット `8aeb8ff`）

- `direwolf.py`: `DirewolfManager.start()`/`_write_config()`が`modem`引数（`"1200"`/`"9600"`）を取るようになり、`MODEM 1200`固定を廃止
- `engine.py`:
  - `resolve_ax25_modem(conn, radio_control)` — `app_settings`の`ax25_baud_mode`キー（`"auto"`/`"1200"`/`"9600"`、デフォルト`auto`）を読み、autoの場合は選択中トランスポンダーの`transmitters.baud`列（`RadioControlWidget.current_transmitter()`、今回新設のgetter）を見て9600か判定。9600以外・未選択なら1200にフォールバック
  - `restart_if_modem_changed(new_modem)` — DirewolfのMODEM設定は起動時に読み込む設定ファイルの値であり実行中に動的変更できないため、衛星切り替え等でbaudが変わった場合はDirewolf自体を裏で再起動する（owner参照カウントは変更しない）
- `aprs_tab.py`（「Station Settings」枠）・`telemetry_tab.py`（「Input Source」枠）双方に Auto/1200/9600 のプルダウンを追加。同じ`ax25_baud_mode`キーを共有するため、片方のタブで変更すればもう片方にも引き継がれる
- テスト: `tests/test_aprs_engine.py`（フェイクの`DirewolfManager`でowner維持・no-op判定等を検証、実Direwolfバイナリ不要）

#### 経路2: SDR単体経由（コミット `fea993f`）

SDR単体（Rig+サウンドカード無し）でも、Direwolfの内蔵G3RUHデコーダーをそのまま使えるようにする経路。**AX.25の復号自体をPythonで再実装するのではなく**、SDRのI/Qから「無線機のDATA端子相当の生の弁別器出力」をソフトウェアで合成し、それをDirewolfのstdinに流し込む方式を採用。

- 新規 `src/comms/aprs/g3ruh_demod.py`:
  - `G3ruhDiscriminator` — `sdr/demodulator.py`のNFM位相差判別器（`np.angle(x[n]*conj(x[n-1]))`）を流用しつつ、①デエンファシスを除去 ②IF帯域幅を広げた復調DSP。出力は48kHz float32 PCM（Direwolfが要求するレートと一致）
  - `G3ruhSdrDemod`（QThread）— `afsk_demod.py`の`AfskDemodulator`と同じく、SDRパイプラインの生I/Qに`pipeline.subscribe()`で直接subscribe（SDR Controlタブの復調モードコンボとは独立）。**これにより他の復調モード（CW Decoder等）と同じSDRを同時に使える**
- `direwolf.py`: `AudioBridge`が`sdr_pipeline`引数を取れるよう拡張。指定時は実サウンドカードの代わりに`G3ruhSdrDemod`をDirewolfのstdinへ接続する
- `engine.py`:
  - `start_sdr_direwolf(owner, pipeline)` — 常時9600bps・受信専用（SDRは送信不可のため）。MYCALLはダミー（`"N0CALL"`、送信しないため実害なし、Telemetryタブの既存Direwolf受信専用セッションと同じ慣習）
  - `sync_sdr_baud(pipeline, target_modem)` — 実行中のSDRセッションを、1200（軽量`AfskDemodulator`、`start_sdr()`）⇄9600（SDR駆動Direwolf、`start_sdr_direwolf()`）の間で切り替える。**この2つはDirewolfのMODEM設定変更ではなく全く別の復号メカニズムの切り替え**であるため、`_last_rig_params is not None`（Rig+サウンドカードDirewolfセッション、9600でも対象外）を除外した上で完全な停止→再起動を行う。owner参照カウントは維持
- `aprs_tab.py`/`telemetry_tab.py`: SDR接続時、`resolve_ax25_modem()`の結果が9600なら`start_sdr_direwolf()`、それ以外は既存の`start_sdr()`に自動分岐。トランスポンダー変更・baud設定変更のハンドラは`restart_if_modem_changed()`と`sync_sdr_baud()`を両方無条件に呼ぶ（各メソッドが自分が管理しているセッション種別だけに反応し、それ以外はno-opになるよう内部でガードしているため、呼び出し側で分岐する必要がない）
- テスト: `tests/test_g3ruh_demod.py` — 合成信号（一定周波数オフセットのI/Q）を`G3ruhDiscriminator.process()`に通し、理論値（`delta_f / DEVIATION_HZ`）に収束することを検証。単に「クラッシュしない」だけでなく判別器の数値的な正しさを確認済み

#### SDR単体経由（9600bps）実信号での検証完了（2026-09-12）

地上系JAPRSデジピーター網（144.64MHz、9600bps）での実受信IQをRTL-SDR経由で録音し、
`G3ruhDiscriminator`→Direwolf本家G3RUHデコーダーの経路をオフラインで検証したところ、
以下のサンプルレート不一致バグが見つかった:

`G3ruhDiscriminator._build_filters()`の最終間引き段が単純な整数ストライド
（`mid_rate // int(mid_rate / 48000)`）だったため、**現実的などのSDRサンプルレート
（250kHz・1.024/2.4/3.2Msps）でも実際の出力レートは48000Hzちょうどにならず、
常に約50000〜51200Hzになっていた**（`200000/48000=4.1666...`が整数除算で`4`に丸まる
ため、`_INTERMEDIATE_RATE_TARGET=200_000`という定数自体が48000の整数倍でないことに
起因する、入力レートに依存しない恒常的なバグ）。一方`direwolf.py`の`_write_config()`は
`ARATE 48000`を無条件宣言するため、Direwolf自身のG3RUHビットクロック同期に対して
常に4〜6.7%のレート偽り（宣言と実際の音声クロックの食い違い）を与え続けていたことになる。
`g3ruh_demod.py`冒頭のdocstring通り「実際の9600bps G3RUH衛星信号での検証を一度も
行っていない」実装だったため、恐らく一度も正常動作したことがなかったと考えられる。

**修正**: 最終段を`scipy.signal.resample_poly`による厳密な有理数リサンプル
（`math.gcd(48000, mid_rate)`でup/downを求める）に置き換え、宣言レートと実レートを
必ず一致させた。実際に録音したIQを本修正の`G3ruhDiscriminator`に通し、Direwolf本家
（`-B 9600`・`ADEVICE stdin stdout`、アプリと同一構成）にオフラインで流し込んだところ、
修正前は0件、**修正後は実際のAX.25フレームを複数正常デコード**（JAPRS経由の
APRS-ISサードパーティゲートウェイパケット）することを確認した。

`_IF_HALF_BW_HZ`・`_DEVIATION_HZ`（NFM音声用パラメータの流用値）は今回のテストで
特に問題にならなかったため未変更。Rig + サウンドカード経由（外付けG3RUH対応
サウンドカード等の実ハードウェア）でのMODEM 9600自体の実衛星パスでの動作確認は
引き続き未実施。

#### 9600bps G3RUH の感度改善 — IF 帯域の適正化とブロック境界バグの修正（2026-09-19）

KNACKSAT-2（NORAD 67683、400.630 MHz、9600bps G3RUH）の実パスをIQ録音し、再生
（`docs/sdr.md`「IQ録音の再生機能」）してデコードを試みたが1フレームも出なかった。
調査の結果、録音のテレメトリ・バーストは弱すぎて**この録音自体は復号不能**（後述）
だったが、その過程で`G3ruhDiscriminator`に感度を大きく損なう欠陥が2つ見つかり修正した。

**検証方法（重要）**: 9600bps G3RUH AX.25 フレーム（Gaussian BT=0.5、偏移±3 kHz、
約170 ms/フレーム、SDRパイプラインと同じ16384サンプルブロック単位）を合成し、
雑音を加えてアプリの`G3ruhDiscriminator`→Direwolf 本家（`MODEM 9600`、アプリと同一構成）
に流し、**実際にデコードできたフレーム数**（40フレーム中）で比較した。SNRは
「信号電力÷11 kHz帯域の雑音電力」。理想波形（FM無し）を直接Direwolfに流して20/20
デコードできることで、生成器・ハーネス自体の正しさを先に確認している。

1. **IF フィルタがブロックごとに状態を初期化していた（バグ）**。`process()`は16384
   サンプル（約65 ms）ごとに独立に呼ばれるが、IFフィルタ（`lfilter`）が`zi`を引き継がず
   毎ブロック先頭で起動時の過渡応答（63タップ分）が入っていた。1バースト（約170 ms）に
   2〜3回の境界が入るため、**雑音がほぼ無い40 dBでも合成9600bpsフレームが8/40しか
   デコードできなかった**（状態を引き継ぐだけで40/40）。長いフレームほど失敗する。
   → IF・アンチエイリアス・弁別後LPFの各`lfilter`と、弁別器の直前サンプル、間引き位相を
   全て呼び出し間で引き継ぐように変更。
2. **IF が広すぎた（±13 kHz）**。9600bpsの信号は約±6 kHzに収まるが、FM弁別器の出力雑音は
   IF帯域が信号より広いほど急増する。合成信号で測定（255タップ・状態引き継ぎ済み）:

   | SNR (11 kHz) | ±13 kHz | ±8.5 kHz | ±7 kHz | ±6 kHz | ±5 kHz |
   |---|---|---|---|---|---|
   | 10 dB | 0 | 0 | 5 | 21 | 16 |
   | 12 dB | 0 | 14 | 37 | 39 | 36 |
   | 14 dB | 2 | 36 | 40 | 40 | 40 |
   | 16 dB | 35 | 40 | 40 | 40 | 40 |

   狭いほど感度は上がるが周波数誤差（衛星の発振器ずれ・Offset設定ずれ）への許容度が
   下がる（±7 kHzで±2 kHzずれるとSNR 12 dB付近で25〜30/40に低下）。許容度も測って
   **IF半帯域 7.5 kHz + 弁別後LPF 6.5 kHz（101タップ）**を採用（±2 kHzずれでもSNR
   11.5 dBで32〜38/40、13.5 dBで40/40）。弁別器出力のフルスケールは、周波数誤差による
   DCオフセットでクリップしないよう5 kHz→8 kHzに拡大（Direwolfの9600 demodは振幅・
   DCに自動追従するため音量低下の影響は測定上なし）。

   `_Profile`テーブル（`G3ruhDiscriminator(baud=...)`）でボーレートごとに設定する。9600は
   上記。**4800も同日中に追加で狭めた**: 合成4800bps（偏移±1.5 / ±2.4 kHzの両方）で
   IF半帯域・弁別後LPFを格子探索し（IF 3〜5.5 kHz × LPF なし/3.5/4.5 kHz）、周波数誤差
   許容度も測って**IF半帯域4.5 kHz + 弁別後LPF 3.5 kHz + フルスケール8 kHz**を採用した。
   IFを3.5〜4 kHzまで狭めるとSNR 11 dB付近の感度はさらに少し上がるが、±1.5 kHzの周波数
   ずれでほぼ復号できなくなるため、許容度を優先した。プロファイルの無いボーレートは
   従来のIF（±13 kHz・63タップ）のまま。

   （なお、この時点で4800bpsが実信号で復号に成功した記録は無い。ARICA-2の検証は
   `ARATE`必須の発見までで、フレーム復号成功の記録ではない。4800の設定は合成信号の
   測定のみに基づく。）

**アプリの`G3ruhDiscriminator`そのものでの結果**（250 kHz入力、16384ブロック、
デコード数/40。Old=修正前、New=修正後）:

| SNR (11 kHz) | 40 | 20 | 16 | 14 | 13 | 12 | 11 |
|---|---|---|---|---|---|---|---|
| Old | 8 | 10 | 7 | 1 | 0 | 0 | 0 |
| New | 40 | 40 | 40 | 40 | 40 | 39 | 36 |

SDRサンプルレート1.0 / 2.4 Msps（間引き経路）・SNR 14 dBでも Old 3/0 → New 40/40。

**4800bpsの結果**（アプリの`G3ruhDiscriminator`、SNRは5.5 kHz帯域、デコード数/40。
Old=修正前、New=修正後）:

| 偏移 | SNR | 20 dB | 16 | 14 | 13 | 12 | 11 |
|---|---|---|---|---|---|---|---|
| ±1.5 kHz | Old | 11 | 2 | 0 | 0 | 0 | 0 |
| | New | 40 | 40 | 40 | 40 | 32 | 15 |
| ±2.4 kHz | Old | 18 | 18 | 4 | 0 | 0 | 0 |
| | New | 40 | 40 | 40 | 39 | 38 | 22 |

周波数誤差（SNR 16 dB）は±1.5 kHzまで復号を維持（偏移±2.4 kHzで40/40、±1.5 kHzで
35〜40/40）、±2.5 kHzでは復号できない（Oldは低SNRで不安定ながら±2.5 kHzでも一部復号）。
SDRサンプルレート1.0 / 2.4 Msps・SNR 16 dBでは Old 25/0 → New 40/40。

つまり実効感度が約16 dB → 約11 dB（5 dB以上）改善し、雑音の少ない信号でも長いフレーム
が落ちる問題が解消した。実信号（JAPRS 9600bps）での再確認は未実施。

**1200bps（Bell 202 AFSK）も同日中に同じ手当てをした**。`AfskAudioDiscriminator`
（`afsk_audio_demod.py`）は`G3ruhDiscriminator`と全く同じ構造でIFフィルタの状態を引き継いで
いなかったため、`G3ruhDiscriminator`を継承して**共通の処理を使う**形に整理した
（`DiscriminatorProfile`に`deemph_tau_s`を追加し、AFSK側は75 µsのデエンファシスを持つ
プロファイルを渡すだけ）。Bell 202フレーム（約0.8 s、Gaussian無し・トーン1200/2200 Hz、
FM偏移±3 / ±5 kHz、16384ブロック）を合成してDirewolf（`MODEM 1200`）で復号し比較した。
1200bpsは9600bpsと違って、強い信号ではブロック境界の乱れがあってもDirewolfが復号でき
（修正前でも40 dBで30/30）、差は低SNR側に出る。IF半帯域の探索（255タップ）:

| 偏移 | SNR (10 kHz帯域) | ±4 kHz | ±5 | ±6 | ±7.5 | ±9 | ±13 |
|---|---|---|---|---|---|---|---|
| ±3 kHz | 9 dB | 4 | 11 | 15 | 2 | 0 | 0 |
| ±5 kHz | 9 dB | 0 | 28 | 30 | 29 | 29 | 10 |

（デコード数/30。旧IFは±9 kHz・63タップで、フィルタのスカートはさらに広かった。）
周波数ずれ許容度も測って**IF半帯域7 kHz**を採用した（±6 kHzは最も高感度だが、偏移±5 kHzで
2 kHzずれると復号できなくなる。±7 kHzは両偏移で±2 kHzずれを許容し、旧±9 kHzより約2 dB
高感度）。弁別後ローパスと出力フルスケールの拡大は1200bpsでは効果が無かったため入れて
いない。デコード数/30（アプリのクラス、修正前=Old / 修正後=New）:

| 偏移 | SNR (10 kHz) | 20 dB | 14 | 12 | 10 | 9 | 8 |
|---|---|---|---|---|---|---|---|
| ±3 kHz | Old | 30 | 24 | 18 | 1 | 0 | 0 |
| | New | 30 | 30 | 30 | 17 | 3 | 0 |
| ±5 kHz | Old | 30 | 29 | 30 | 28 | 28 | 21 |
| | New | 30 | 30 | 30 | 30 | 30 | 28 |

SDRサンプルレート1.0 / 2.4 Msps（間引き経路）・SNR 12 dBでは Old 7/0 → New 30/30と特に
大きく改善する（旧実装は間引き位相の不連続も重なっていた）。ライブの受信で1200bpsが
強い信号でしか復号できなかったことと整合するが、実信号での再確認は未実施。テストは
`tests/test_afsk_audio_demod.py`。

**未着手の観察（参考）**: 3つのボーレート共通のI/Q直流除去（30 Hz、RTL-SDRのLO直流
スパイク対策）は、中心に同調した狭帯域FMの搬送波成分も削る。直流除去を弱めた場合の
合成信号での効果は、1200bpsでSNR 9〜10 dBの復号数が4→12、18→27/30（約1 dB相当）、
9600bpsではほぼ無し。ただし実SDRの直流スパイクが復号を妨げる効果とのトレードオフ
（実信号なしでは判断不能）のため変更していない。

**KNACKSAT-2 の実録音（2026-09-19）の結論**:
- 録音中の強く見える細い線（ドップラー補正基準から+約19.5 kHz）はテレメトリではない
  （データを含まない連続キャリア）。実テレメトリは公称周波数（0 kHz付近）に**30秒周期
  （録音の 16+30k 秒）・約185 ms・幅約11 kHz**のバーストとして現れる。SatNOGSの
  同一パス観測（局4394）が400.630 MHzで同時刻にフレームをデコードしている
- 自局でのバースト SNR は最大でも+4〜+8 dB（11 kHz帯域、録音256〜376秒。他の時間帯は
  雑音以下）。修正後の復号限界（約11〜12 dB）に**4〜8 dB足りず**、修正前・修正後とも
  Direwolf で0フレーム（雑音由来の偽候補1件のみ）。受信系（アンテナ・LNA）または高仰角
  パスの改善が必要
- Offset は0付近（バースト中心は約−0.5 kHz）。強い線に合わせて+20 kHzにしても復号
  できない

**Direwolf の設定ファイルパスの落とし穴（検証ハーネス作成時に発覚）**: Direwolfは
`-c`に渡す設定ファイルのパスが約100文字を超えると**黙って切り詰め**、設定を読めずに
デフォルト動作（stdinを読まない）へ落ちる。長いパスで一括テストすると「全ケース0フレーム」
という一見もっともらしい結果になる（当初の実録音検証がこれで無効だった）。カレントを
設定ファイルの場所に移して**相対パス**（短い名前）で渡すこと。アプリ本体は
`tempfile.mkstemp`の短いパスなので影響なし。

**テスト**: `tests/test_g3ruh_demod.py` — ブロック境界回帰（250 kHz・間引き経路、9600/4800）、
ブロックサイズ非依存、狭IF（9600・4800）が帯域外の強い干渉波を除去する（プロファイル無しの
レガシーIFは通す）こと、各ボーレートの信号帯域を正しく通すこと。ブロック単位のリサンプル（`resample_poly`）は
ブロック先頭の1〜2サンプルにごく小さな端点リップル（最大約0.1）を残すが、合成信号の
デコード結果（40/40）には影響しなかったため未変更。

#### 感度の再測定ツール `scripts/g3ruh_sensitivity.py` と GRBBeta 実録音の結論（2026-09-19）

上記の検証ハーネスは使い捨てだったため、同じ測定をいつでも再現できる開発用ツールとして
`scripts/g3ruh_sensitivity.py` を追加した（アプリ本体からは使われない）。同じ250 kHz IQを
**Direwolf経路**（アプリの`G3ruhDiscriminator`→Direwolf 本家）と**gr-satellites**
（`gr_satellites 60237 --rawfile … --iq`、Telemetryタブのgr-satellitesモードと同じ呼び出し）の
両方に流し、デコード数を比較する。

- `sweep`: 合成9600bps G3RUHフレームを雑音に埋めてSNR（11 kHz帯域）ごとに40フレームの
  復号数を表示。`--offset-hz`（周波数誤差）・`--preamble-flags`・`--decoders`で条件を変える。
  デモ復調チェーンの変更で感度が落ちていないかの確認や、復号限界の測定に使う
- `file`: 実録音（SDR ControlタブのIQ録音WAV、または生`.cf32`）を両経路に通す。
  `--start`/`--duration`（秒）で長い録音の一部だけを切り出せる
- Direwolfは`KISSPORT 0`/`AGWPORT 0`で起動するので、アプリ起動中でも実行できる

基準値（2026-09-19、合成信号）: 50%復号点は**Direwolf経路が約12.5 dB、gr-satellitesが約14 dB**
（11 kHz帯域SNR）。どちらも周波数誤差±2 kHzまで許容し、±4 kHzで失敗する。プリアンブル長
（20〜100 ms）は結果を変えない。gr-satellitesは生IQを自前の復調器で処理するため、
Direwolf経路のIF調整（上記）とは無関係で、追加のチューニングは不要。合成信号は理想的な
GFSKなので、実衛星ではこれより悪くなりうる（上限値として扱うこと）。

**GRBBeta（NORAD 60237、UHF 436.785 / VHF 145.935 MHz、9600bps G3RUH）の実録音
（2026-09-19 09:11:46 UTC、最大仰角51°）の結論**: 録音は前半VHF・後半UHF。
- VHF前半: ±12 kHzのどのオフセットにもバーストなし（検出下限はS/N約−5 dB）。
  ノイズフロアはUHFより約12 dB高く、広帯域インパルス雑音を含む
- UHF後半: 0 kHzに幅±4 kHz・約0.2秒のバーストが4本（09:18:04.4 / 09:18:06.8 /
  09:18:24.5 / 09:19:34.5）。11 kHz帯域S/Nは約−3.6 / −1.0 / −0.4 / +2.5 dBで、
  Direwolf経路の限界（約12.5 dB）に10〜16 dB足りず、Direwolf・gr-satellitesとも0フレーム。
  周波数ずれは−25〜+65 Hzで問題なし
- 同じパスのSatNOGS観測（別地点・最大仰角76°）ではUHFで6フレーム（09:10:51〜09:16:09）、
  VHFで1フレーム（09:21:36）。直近13時間ではVHF 3フレーム対UHF約70フレームで、
  **衛星は主にUHFで送信する**。UHFに固定して受信するのが有利
- 結論: ソフトウェア側の問題ではなく受信レベル不足。改善にはアンテナ・LNAなどの受信系
  （上記KNACKSAT-2の結論と同じ）

#### デコードに必要な最低SNRの目安（2026-09-19 整理。ⓘ ボタンは 2026-09-24 削除）

（この表は Telemetry タブの ⓘ ボタンのウィンドウの元データだったが、2026-09-24 に ⓘ ボタンごと削除した。
衛星系では実現困難な値で目安として不適切、というユーザー判断。測定記録として残す。）
数値は下記の**合成信号での測定**で、実衛星では変調・偏移・フレーム長が異なる目安。
**SNRは「信号電力÷その信号自身の帯域内の雑音電力」**（帯域: 9600 = 11 kHz、4800 = 5.5 kHz、
1200 = 10 kHz）。アプリはSNRを数値表示しないので、利用者はウォーターフォールで判断する。

**約90%のフレームがデコードできるSNR（dB）**:

| 速度 | Direwolf | gr-satellites（長い前置信号あり） | 信号帯域 | Direwolfの周波数許容差 |
|---|---|---|---|---|
| 1200 bps AFSK | ≈ 11 | ≈ 10 | 10 kHz | ±2 kHz |
| 4800 bps G3RUH | ≈ 13 | ≈ 16以上（16 dBで80%） | 5.5 kHz | ±1.5 kHz |
| 9600 bps G3RUH | ≈ 12 | ≈ 14 | 11 kHz | ±2 kHz |

**測定条件と生データ**（デコード数／N。Gaussian BT=0.5・偏移は下記・250 kS/s・16384ブロック）:

- **Direwolf**（本セッションで調整済みの `G3ruhDiscriminator` / `AfskAudioDiscriminator` 経由、
  `MODEM 9600` / `4800 G3RUH` / `1200`）
  - 9600（偏移±3 kHz、N=40）: 16 dB 40 / 14 dB 40 / 13 dB 40 / 12 dB 39 / 11 dB 36
  - 4800（N=40）: 偏移±1.5 kHz — 14 dB 40 / 13 dB 40 / 12 dB 32 / 11 dB 15、
    偏移±2.4 kHz — 14 dB 40 / 13 dB 39 / 12 dB 38 / 11 dB 22
  - 1200（N=30）: 偏移±3 kHz — 14 dB 30 / 12 dB 30 / 10 dB 17 / 9 dB 3、
    偏移±5 kHz — 10 dB 30 / 9 dB 30 / 8 dB 28
- **gr-satellites**（`gr_satellites <機種> --rawfile x.cf32 --iq --samp_rate 250000 --hexdump`、
  設定を変えていない現状のまま。9600=`ACRUX-1`、4800=`BOTAN`、1200 AFSK=`AmicalSat`、N=30、
  バースト先頭の前置信号0.5秒）
  - 9600: 16 dB 30 / 14 dB 28 / 13 dB 21 / 12 dB 7 / 11 dB 2
  - 4800: 16 dB 24 / 14 dB 15 / 13 dB 10 / 12 dB 4 / 11 dB 1
  - 1200 AFSK: 12 dB 30 / 11 dB 30 / 10 dB 28 / 9 dB 25 / 8 dB 3
  - 1200 AFSK ではDirewolfより約1〜2 dB感度が良く、4800/9600ではDirewolfより約2〜4 dB悪い

**gr-satellitesは前置信号（プリアンブル）が短いバーストを取りこぼす**（雑音がほぼ無くても）。
9600・`ACRUX-1`・N=30・バースト間300 ms の無音、前置信号の長さ別（16 / 20 / 30 dB）:
33 ms（フラグ40個、Direwolfの測定条件）14 / 12 / 17、166 ms 21 / 26 / 26、
498 ms 28 / 30 / 30、996 ms 28 / 30 / 30。同じ信号をバースト間の無音なしで連続送信すると
33 ms前置信号でも 12 dB 11 / 14 dB 23 / 16 dB 27 / 20 dB 28。**Direwolfは33 msの前置信号で
40/40**（帯域内の同期がゆるい）。つまり短いバースト（例: KNACKSAT-2の約185 msバースト全体）
にはDirewolfのほうが向く。gr-satellitesの周波数許容差は**未測定**。

**注意**: (1) 合成信号のみの測定で、実衛星・実SDRでの確認は未実施。(2) 上記はSNRが不足して
いない場合の話で、SDRのサンプル欠落（音声出力オン時の旧不具合、同日修正）があると
これらの値でも復号できない。(3) KNACKSAT-2の実録音（2026-09-19）のバースト SNR は
+4〜+8 dB（11 kHz帯域）で、どちらのデコーダーの限界にも届かなかった。

#### SDR 4800/9600bps のコヒーレント MSK 検波・1200bps 衛星用前段（2026-09-24 実装）

**きっかけ**: Telemetry タブで OrigamiSat-2（1200bps AFSK）と ARICA-2（4800bps GMSK）の
IQ 録音をどうしてもデコードできなかった。他局（北九州局の QFH など）は同じパスで
数十〜80 フレームを受信しており、内容も公開されている。以下は**その公開フレームと
自分のデコード結果を突き合わせて**確認した（ARICA-2 のバースト 1 は先頭 24 バイトが
完全一致）。調査の過程で「SNR が低いからデコードできない」という結論に何度も逃げたが、
実際は復調器の前段と復調方式に改善余地があった。

**原因と対策（要点）**

| 速度 | 原因 | 対策 |
|---|---|---|
| 1200bps | FM 弁別器の IF が広すぎ（±7 kHz）、低 SNR の FM 特有の**クリック雑音**が音声を壊す | `afsk_audio_demod._AFSK_SATELLITE_PROFILE`（下記）。Telemetry タブ専用 |
| 4800/9600bps | 弁別器＋Direwolf は約 12〜13.5 dB の Eb/N0 を要する。同じ信号を Direwolf / SatNOGS(gr-satnogs) / GNU Radio `gmsk_demod` / gr-satellites に通しても**どれも同じ数フレームで頭打ち**（＝復調器の実装差ではなく方式の限界） | **コヒーレント MSK 検波**（`comms/aprs/coherent_msk.py`）。約 4 dB 感度が上がる |

**1200bps の衛星用前段**（`AfskAudioDiscriminator(satellite=True)`、実録音 OrigamiSat-2
2026-09-23 で従来 0〜1 フレーム → 20〜21 フレーム、送信 24 フレーム中カウンタ 18〜19 個を回収）:
IF を ±5 kHz（従来 ±7 kHz）、弁別器を約 50 kHz で動かす（`disc_rate_hz`）、IF 包絡線が
10 ms 平均の 0.5 倍を下回る所で出力を絞る（`env_weight`、クリックは包絡線の谷で出る）、
出力を ±2.5 kHz でクランプ（`clamp_hz`）、ディエンファシスなし（ON/OFF で結果は同一だった）。
**クランプは偏移が小さいと分かっている衛星専用**（地上 APRS の ±5 kHz を歪ませる）ため、
Telemetry タブだけが `start_sdr_direwolf(..., satellite=True)` を渡し、APRS タブは従来のまま。
`DiscriminatorProfile` に `clamp_hz` / `env_weight` / `disc_rate_hz` を追加した（既定 None で
既存プロファイルの挙動は不変）。

**コヒーレント MSK 検波の仕組み**（変調指数 h=0.5＝偏移 baud/4 の GMSK/GFSK 専用）:
8 sps にリサンプル→LPF（4800: 3.5 kHz / 9600: 7 kHz）→シンボル境界のサンプルに
`(-j)^k` を掛けると BPSK になる→2 乗して搬送波位相を追跡（**位相は unwrap する**。
`angle()/2` のままだと分岐が跳ぶたびに 1 ビット誤る。最初の実装はこれで 12 dB でも 0.8% の
誤り下限に張り付いた）→半正弦整合フィルタ（2 シンボル幅）で I/Q を判定→差動デコード→
G3RUH デスクランブル→NRZI→HDLC（CRC-16/X.25）。タイミングは 8 位相×2 極性を総当たりし、
**CRC が通ったフレームだけ**を出力する。フレームは CRC を除いたバイト列で返し、AX.25 として
解釈できるか（`decode_ax25`）は既存の処理に任せる。**ARICA-2 のフレームは HDLC/CRC は
AX.25 と同じだが、中身が AX.25 のアドレス部ではない**（先頭 `76 xx`、100 バイト固定）。
Direwolf が「(Not AX.25)」と出すのはこのため。`raw_frame_received` にはそのまま流れる。

**3 通りの併用（2026-12-15 追加）**: `decode()` は各チャンクを (1) 従来どおり (2) 位相平均の窓を短くする
（片側 12→5 シンボル） (3) 衝撃性ノイズを抑えてから（`suppress_impulses()`。USP 復号器と共用）の 3 通りで復号し、
CRC 一致フレームを合流する。(2)(3) は単独で置き換えると取りこぼしが出るので**置き換えではなく併用**。
実録音の結果: ARICA-2 213→226（12/10）・8→12（12/11）・24→24（12/05）、UNISAT-7（9600bps、3 本）は増減なし。
処理量は約 3 倍（GPD で録音時間の 1 割前後）。USP で効いた「フレーム位置に合わせた復調し直し」は、
区切り位置をずらしても結果が変わらなかったので AX.25 には入れていない。

**ストリーム処理**: `CoherentMskStream` が I/Q を 2 秒チャンク・1 秒オーバーラップで
処理する（フレームは終了から最大 1 チャンク遅れて出る）。オーバーラップとタイミング位相・
極性の多重デコードによる重複は (内容, 時刻) で除去する（実際に再送された同一フレームは
別物として残る）。信号ゲート（帯域内電力が雑音床の 1.3 倍を超えるチャンクだけ処理）で
無信号時の CPU を節約。速度は実時間の約 15〜20 倍（macOS）。

**エンジン統合**（`AprsEngine`）: 4800/9600 の SDR セッションは、**コヒーレント検波と
Direwolf を並列**に動かし、両方のフレームを `_handle_frame()` で合流・重複除去する
（4 秒窓。コヒーレントが遅れて出すため）。**コヒーレント検波は h=0.5 でないと機能しない**
（合成信号で偏移 ±3 kHz@9600（h=0.62）は 12 dB でも 0/20、±1.8 kHz も 0/20）ので、
従来の弁別器＋Direwolf を捨てられない。Direwolf の実行ファイルが無くてもコヒーレントだけで
動く。`sync_sdr_baud(pipeline, modem, satellite)` は 1200bps のみ `satellite` の違いで
再起動する（4800/9600 では無関係）。

**実測**（`scripts/g3ruh_sensitivity.py`、`--decoders coherent` を追加）:

| 条件 | 従来の最良 | コヒーレント |
|---|---|---|
| 4800bps 合成 50% 点（Eb/N0） | 約 12〜13.5 dB（差動検波・Direwolf・`gmsk_demod`） | **約 8 dB**（10 dB で 28/30、12 dB 以上で 30/30） |
| 9600bps 合成 50% 点（11 kHz 帯 SNR） | 約 12.5 dB（Direwolf）、14 dB（gr-satellites） | **約 8.5 dB**（11 dB 以上で 20/20。60 フラグの前置で 10 dB でも 20/20 vs Direwolf 0/20） |
| 実 ARICA-2（2026-09-24、3 バースト） | Direwolf 最大 4、SatNOGS 1、gr-satellites 4、`gmsk_demod` 4 | **43 フレーム（34 種類）**。バースト 1 の 10 フレームは他局の公開データと一致 |

**注意点・限界**

- 変調指数 h=0.5 専用（上記）。地上の 9600bps など偏移が違う信号は Direwolf 側が拾う。
- 実 9600bps 信号でのコヒーレント検波の検証は**合成信号のみ**（実録音で 9600bps の GMSK が
  デコードできた例がまだない。GRBBeta は信号自体が弱すぎた）。
- 実 4800bps は ARICA-2 の 1 パスのみで調整した。他衛星・他パスでの追加検証が望ましい。
- 1200bps の衛星用前段は OrigamiSat-2 の 1 パスに合わせて調整（クランプ 2.5 kHz など）。
  偏移が大きい衛星（例: ISS の APRS ±5 kHz）ではクランプが効きすぎる恐れがある。
- 4800/9600 の SDR セッションは Direwolf とコヒーレントの 2 つを動かすため CPU 負荷が増える
  （無信号時はゲートで軽い）。
- 「Rig + サウンドカード」経路は従来どおり Direwolf のみ（コヒーレント検波は SDR の生 I/Q が必要）。

**再現手順**: 合成信号 `python scripts/g3ruh_sensitivity.py sweep --snr 12 10 --decoders direwolf coherent`、
実 IQ 録音 `python scripts/g3ruh_sensitivity.py file <x.iq.wav> --decoders coherent`。
テストは `tests/test_coherent_msk.py`（合成 4800/9600 を SNR・搬送波ずれ・ブロックサイズ・
チャンク境界・2.4 Msps で）、`tests/test_afsk_audio_demod.py`（衛星プロファイル）、
`tests/test_aprs_engine.py`（並列セッション・重複除去・再起動条件）。

**教訓**: 複数の独立した復調器（Direwolf / gr-satnogs / GNU Radio / gr-satellites）が同じ
信号で同じ所で頭打ちになるなら、原因は個々の実装ではなく**方式の限界**（ここでは FM 弁別器の
しきい値効果）。「SNR が低い」で結論する前に、公開されている他局の受信データ（フレームの中身）を
正解として、ビット単位の誤り率で方式を比較すること。なお以前の「自前で復調を再実装して失敗した」
教訓（1200bps、2026-09-13）は、検証手段（他局データ・合成信号での感度曲線）が無かった時の話で、
今回は両方を使って原理的な利得（約 4 dB）を確認した上で追加している。

#### SDR経由9600bpsが実機で終日デコードせず — 推測での2回の「根本原因」修正が的外れだった顛末（2026-09-12）

上記のオフライン検証（録音IQ→Direwolf）でリサンプル不一致を修正した後も、ユーザーが
実際にアプリを起動してSDR受信を試すと**9600bpsは依然として一切デコードしなかった**。
「今後は推測で修正せず、必ず診断ログを見てから修正すること・診断ログは動作確認できるまで
削除しないこと」という運用ルールが確立したのはこの調査の最中（ユーザーからの明示的な
指摘2回）であり、以下の(1)(2)は**そのルール確立前に、診断ログの確証なしに「これが原因だろう」
という推測だけで実装し、実際には症状を解消できなかった**修正である。(3)(4)がログの実測値から
特定した真因。

1. **【推測・効果なし】`AudioBridge.run()`のstdout読み取りが受信専用セッションで永久に
   ブロックする問題**（コミット`dfa87b3`）: `self._proc.stdout.read()`のブロッキングループが
   `stop()`後も終了せず、スレッドがゾンビ化し得ることに気づき先に修正した。実在するバグ
   ではあったが、これ単体では9600bpsが復調できない症状は変化しなかった。
2. **【推測・効果なし】`G3ruhSdrDemod(parent=self)`のスレッドまたぎQObject生成問題**
   （`551d5c2`に統合）: コンソールに`QObject: Cannot create children for a parent that is
   in a different thread`という警告が出ていたことから、`AudioBridge.run()`内で
   `G3ruhSdrDemod`に`parent=self`を渡していたのが原因（`AudioBridge`自身の親子関係は
   Qtメインスレッドだが`run()`は`AudioBridge`自身のワーカースレッド上で動く）と判断し
   `parent=self`を削除した。この警告自体は解消したが、これも単体では9600bps復調が
   直らなかった。
3. **【ログの実測値から特定・真因1】`SDRPipeline.unsubscribe()`がバインドメソッドの
   identity比較で一致判定しており、実際には一度もsubscriberを削除できていなかった**
   （`src/sdr/pipeline.py`、コミット`0914f7d`）。Pythonでは`obj.method is obj.method`は
   毎回別オブジェクトが生成されるため`False`になる（`obj.method == obj.method`は`True`）。
   `unsubscribe()`は`c is not callback`でフィルタしていたため、`subscribe()`側の
   `callback not in self._subscribers`（`==`ベース）で追加はできても、`unsubscribe()`側では
   絶対に該当要素を除去できていなかった。この結果、1200↔9600の切り替えや再起動のたびに
   **古い復調セッションが「ゾンビ」として購読リストに残り続け、新しいセッションと同時に
   生のI/Qを受け取り続けていた**（両者が競合し、下流の状態が実質的に壊れていた）。
   Python REPLで`f.bar is f.bar`→`False`・`f.bar == f.bar`→`True`、旧ロジックでは
   `remove`相当が一度も効かないことを直接再現してから修正（推測ではなく実証してから
   のコミット）。`subscribe()`と同じ`==`ベースの比較に統一。
4. **【ログの実測値から特定・真因2】`audio_ready` Signalが`_rx_callback`（プレーンな
   クロージャ、QObjectのメソッドではない）に対して、Qtの自動接続タイプ判定では
   スレッドをまたいだ配送を確実に行えていなかった**（`direwolf.py`、`551d5c2`）。
   診断ログで`G3ruhDiscriminator.process()`は800回以上連続で正常に音声を生成し
   続けている（`empty=0/800`等）のに、`_rx_callback`側の呼び出しカウンタは**最初の
   1回で止まったまま増えない**ことを確認し、初めて「復調自体は成功しているのに
   Direwolfへ音声が届いていない」という真因を特定した。
   `sdr_demod.audio_ready.connect(_rx_callback, Qt.ConnectionType.DirectConnection)`
   と明示することで解消。

**この4件すべてを適用した状態で、ユーザーが実機で9600bpsのデコード成功を確認済み**
（2026-09-12）。(1)(2)は単体では無効だったが、(3)(4)と合わせて動作する状態になった
ため撤回はしていない（実在するバグの修正ではあった）。診断ログ（`push_samples()`・
`run()`の受信/処理カウンタ、`_rx_callback`呼び出しカウンタ等）はユーザー確認後も
現時点では削除していない。

#### `ARATE 48000` 明示が必須と判明（ARICA-2 4800bps G3RUH 実信号検証、2026-07-12）

上記の未検証事項とは別に、4800bps G3RUH（ARICA-2）の実信号受信検証で、`direwolf.conf`に
`ARATE 48000`を明示しないとデコードできないことが判明した。`_write_config()`
（`src/comms/aprs/direwolf.py`）は元々`ADEVICE stdin stdout`のみで、実際に音声を供給する
レート（`AudioBridge`・`G3ruhSdrDemod`とも常に48kHz固定）をDirewolfに伝えていなかった。
`stdin`からの生PCMパイプにはWAVヘッダーが無いため、Direwolfはサンプルレートを自力で
推測できず、宣言なしでは誤ったレート前提でデコードしていたと考えられる。

**修正**: `_write_config()`に`ARATE 48000`を無条件で追加（1200/4800/9600すべての
MODEM設定に対して常に出力）。`tests/test_direwolf.py`に
`test_write_config_always_declares_arate_48000()`を追加して回帰を防止。

**教訓**: `MODEM`行（変調方式・ボーレート）が正しくても、`ADEVICE stdin stdout`で
生PCMパイプを使う構成では`ARATE`でサンプルレートを別途明示しないとデコードが成立しない。
`ARATE`の値そのものが正しくても、実際に供給する音声の実レートが一致していなければ
同じ症状になる——2026-09-12に見つかった`G3ruhDiscriminator`のリサンプル不一致
（上記「SDR単体経由（9600bps）実信号での検証完了」参照）がまさにこのパターン。

#### 1200bps SDR単体経路（`AfskDemodulator`）の実装不備の発見・修正（2026-09-12）

ユーザーがRTL-SDR経由でAPRS受信を試したところ、無線機+サウンドカード経由（Direwolf）は
正常デコードするのに、SDR単体経由（`AfskDemodulator`、`afsk_demod.py`）は**一度も
デコードしない**という報告があった。周波数・PPM（1ppm、問題なし）を確認した上で
コードを精査したところ、独立した3つのバグが見つかった。いずれも「クロック同期の
追加」という当初の依頼を実装・検証する過程で発覚したもので、3つとも修正しないと
デコードは一切成立しない:

1. **シンボルクロック同期（PLL）が存在しなかった**: 元の実装は固定のブロック内グリッド
   （`i*sym_samples+sym_samples//2`）でトーンをサンプリングしており、送信側（衛星や
   デジピーター）の独立したクロックに追従する仕組みが皆無だった。トーン遷移
   （＝必ずシンボル境界で発生）を検出するたびにサンプリング位相を補正する
   デジタルPLLを追加。
2. **`_HdlcState.push_bit()`のビットスタッフィング処理バグ**: 閉じフラグ（0x7E）
   自身が持つ6連続の1ビットが、5連続超過のビットスタッフィング違反として誤って
   アボート扱いされ、シフトレジスタがフラグを認識する1ビット前に必ずフレームを
   破棄していた。**信号品質に関係なく、正常な閉じフラグ経由では原理的に一度も
   フレームを返せない**という、実装当初から存在していた致命的バグ。アボート閾値を
   6連続（フラグ由来）と7連続以上（真の違反）を区別するよう修正。
3. **ボックスフィルタのブロック境界破損**: 1シンボル幅の平滑化に
   `np.convolve(mode="same")`を`push_samples()`呼び出しごとに単独計算していたため、
   SDRPipelineの1ブロック（16384サンプル、約15〜65ms相当）境界ごとに暗黙のゼロ
   パディングで数サンプル分が破損していた。実際のAPRSパケット長（数百ms）はブロック
   境界を複数回またぐため、ほぼ必ずどこかで壊れていた。履歴を`_box_state`として
   次回呼び出しに引き継ぐストリーミング方式に変更。

さらに、これら3件を修正した後も実受信でデコードしないとの再報告を受けて調査したところ、
RTL-SDRのLO自己混信によるDCスパイクが同調中心周波数（＝復調に使う搬送波の位置）に
直接乗ることが判明。SDR ControlタブのNFM音声復調パス（`sdr/demodulator.py`の
`Demodulator._remove_dc()`）は既にこれを除去していたが、`AfskDemodulator`は生I/Qを
1段階手前（`pipeline.subscribe()`）でタップしているためこの除去処理を受けておらず、
「音は綺麗に聞こえるのにビット単位のデコードだけ失敗する」症状と一致した。同じ
30Hzハイパスフィルタ設計を追加。

合成信号（送信機クロック誤差±200ppm・DCオフセット注入・実際のSDRPipelineと同じ
16384サンプル単位のチャンク処理）で検証済み。ただし2026-09-12時点で**1200bpsの
実信号での受信確認はまだ完了していない**（後述「地上系でのBaud「自動」の制約」参照
——テスト時に9600bps信号を誤って1200bpsとして処理しようとしていた可能性があり、
1200bpsパケットの実受信自体の待機・再確認が必要）。

コミット: `3524645`（PLL・HDLC・ボックスフィルタ）、`20b59cf`（DC除去）。

#### 瞬時周波数への固定しきい値比較が原理的に誤りと判明・mark/space電力比較へ置き換え（2026-09-12、未検証）

上記3件＋DC除去を修正した後も、ユーザーは実際に144.66MHzで1200bps信号を受信し続けたが
依然として一度もデコードしなかった。`_HdlcState.push_bit()`の診断ログ（フラグ検出の
たびに`was_in_frame`・直前フレーム長・16進プレビューを毎回記録するもの）を見ると、
**ほぼ毎回のフラグ検出直後で`was_in_frame=False`**（＝フラグとフラグの間にまともな
ペイロードが全く蓄積されていない）というパターンが継続していた。この時点で一度
「そもそも受信ウィンドウに本物のパケットが無い（ノイズ）のでは」という仮説を出したが、
**ユーザーから「1200の信号の山を波形上で何度も目視確認済みであり、ノイズではなく
コードのバグである」と明確に否定された**。以後は推測を避け、診断ログの実測値のみに
基づいて調査する方針に切り替えた。

`_process()`に、1シンボル分平滑化した瞬時周波数（`smoothed`、当時のトーン判定に
使っていた値そのもの）の分布統計（min/mean/max/std）と、しきい値1700Hzを超える
サンプル割合（`space_frac`）を記録する診断ログを追加したところ、以下が繰り返し
観測された:

- `smoothed`は**0Hz付近を中心に概ね±3600Hz程度で左右対称**に分布（meanがほぼ0）
- `space_frac`（1700Hz超の割合）は**2〜9%程度**にとどまり続けた

AX.25のNRZI＋ビットスタッフィング済みビット列であれば、mark/space両トーンの
出現時間は概ね拮抗するはずであり、0Hz中心の左右対称分布・space側2〜9%という値は
「本物の1200/2200Hzの2値信号」というモデルと矛盾する。これは、無線機のFM変調を
経由したBell 202信号をSDR側で位相差検波すると、**その出力（瞬時周波数）は
"1200"や"2200"という値そのものにはならず、無線機自身のFM偏移量（数kHzオーダー、
未知・機種依存）を振幅として、トーン自身の周波数（1200Hzまたは2200Hz）で振動する
交流波形になる**ためと判断した。従来の実装（`smoothed >= 1700Hz`という固定レベル
しきい値判定）は、この交流波形ではなく「トーンごとにinst_freqがほぼ一定値に張り付く
直接FSKベースバンド信号」を暗黙に前提としており、**Bell 202-over-FM信号に対しては
原理的に成立しない**アルゴリズムだった（無線機+サウンドカード経由の1200bpsが
既に成功している事実と矛盾しない — Direwolf自身のAFSKデコーダーは元々レベル
しきい値ではなく、まさにこの交流波形に対する1200Hz/2200Hzの帯域通過フィルタ＋
電力比較〈Goertzel方式〉を使っており、今回のSDR側の修正はDirewolfと同じ検出原理に
揃えるものである）。

**修正**（コミット`34586cc`）: `_process()`のトーン判定を、瞬時周波数への固定
しきい値比較から、1200Hz・2200Hzそれぞれへの直交ミキシング（`inst_freq * exp(-j2πf_tone·n/Fs)`、
ローカル発振器の位相はブロック境界をまたいで連続保持）＋1シンボル幅のストリーミング
ローパス（既存のボックスフィルタ状態パターンをcomplex型に拡張）による`mark_power`/
`space_power`比較（`space_power > mark_power`）に置き換えた。PLL・HDLC・残差処理の
インターフェース（`tones`をサンプル単位のbool配列として渡す契約）は変更していない。
診断ログは削除せず、`smoothed`の分布統計の代わりに`mark_power`/`space_power`それぞれの
min/mean/max・`space_frac`・トーン遷移回数を記録する内容に更新した。

**2026-09-12時点のステータス: 未検証。** ユーザーの実受信試験は翌日（2026-09-13）
実施予定であり、本修正が実際に1200bpsのデコードを成立させるかどうかはまだ
確認できていない。診断ログは実受信での動作確認が取れるまで削除しないこと
（`feedback_keep_diag_logs_until_fixed`メモリ参照）。

#### 地上系（衛星未選択）でのBaud「自動」の制約（2026-09-12）

`resolve_ax25_modem()`（`engine.py`）の「自動」判定は、**受信信号を解析して1200/9600を
判別する仕組みではない**。Radio Controlタブで現在選択中の衛星トランスポンダーの
SATNOGS DB上の`baud`列を読むだけであり、地上系受信（衛星・トランスポンダー未選択、
`current_transmitter()`が`None`）の場合は`xpdr is None`となり**無条件に1200bpsへ
フォールバックする**。

このため、地上系で9600bps（例: JAPRSデジピーター網の144.64MHz）を受信する場合、
Baudを「自動」のままにしておくと常に1200bps（`start_sdr_direwolf(modem="1200")`）が
起動してしまい、9600bpsのG3RUH信号は原理的にデコードできない。**Baudを手動で「9600」
（または該当するレート）に選択する必要がある。**

信号ベースの自動判定（受信IQから実際に1200/9600を判別するロジック）は未実装。
今回はドキュメント化のみとし、実装は見送った。将来対応する場合は
`aprs_tab.py`/`telemetry_tab.py`のBaudコンボの「自動」選択時の挙動として、
1200/9600それぞれのDirewolfセッションを短時間並行起動して信号の有無で判定する、
等の設計が考えられる。

#### 1200bpsもDirewolf経由方式へ全面移行（2026-09-13、実受信で解決確認済み）

上記の`AfskDemodulator`（mark/space電力比較方式）修正後も、ユーザーが実受信で試した
ところ依然デコードしなかった。録音したIQのオフライン解析で、診断ログに新設した
「間引き前の生の瞬時周波数」統計から、実信号に**約-20,200Hzの一定したオフセット**が
繰り返し現れることを発見し、一度は「144.64MHzの9600bps信号（20kHz離れているだけで
250kHz受信帯域内に同時に入る）が漏れ込んでいるのでは」という仮説を立てて帯域通過
フィルタ追加を提案した。しかし**ユーザーがスペクトラムを直接確認した結果、
9600bpsと1200bpsが同時に発射されている場面はほとんどなく、1200bpsだけを受信して
いることが明確な状況でもデコードできていない、との指摘があり、この仮説は撤回した**
（実際のオフセットの正体は追跡していない）。

ここでユーザーから決定的な方向転換の指示があった: **「そもそも、direwolfに正しい
信号が届いていない、というのが最も可能性が高いはずです。direwolfにまかせておけば、
普通にデコードできるはずなのに、なぜ、余計なことをいろいろしようとするのか。
余計なことをせず、direwolfに正しく入力することを考えろ」**。無線機＋サウンドカード
経由の1200bpsは終始問題なくDirewolf本家でデコードできていたという事実（このセッション
全体を通じて一度も揺らいでいない）を踏まえると、**自前でBell202のトーン検出・PLL・
HDLCを再実装し続けること自体が誤ったアプローチだった**、という指摘だった。

**最終的な設計変更**: 9600bps G3RUH（`g3ruh_demod.py`）が既に採用している「SDRの生I/Q
から適切な音声を復調し、Direwolf本家のデコーダーに渡す」という方式に、1200bpsも統一した。

- 新規`src/comms/aprs/afsk_audio_demod.py`: `G3ruhDiscriminator`と全く同じ構造
  （DC除去→中間レート200kHzで位相差検波→正確な48kHzへの有理数リサンプル）に、
  **de-emphasis段を追加**した`AfskAudioDiscriminator`/`AfskAudioSdrDemod`。G3RUHは
  de-emphasisなしの生判別器出力が必要なのに対し、Bell202のトーンは無線機の通常の
  音声経路（de-emphasis込み）を通るため、ここが唯一の設計上の違い
- `direwolf.py`の`AudioBridge`がmodemに応じて`AfskAudioSdrDemod`（1200）／
  `G3ruhSdrDemod`（4800・9600）を選択するよう変更
- `engine.py`の`start_sdr()`（自前Python実装の呼び出し口）を削除し、1200bpsも
  `start_sdr_direwolf(modem="1200")`に統一。`sync_sdr_baud()`も「2つの復調
  メカニズムを切り替える」ロジックから「同一メカニズム内でmodemを変更する」だけの
  単純な形に整理
- 自前実装だった`src/comms/aprs/afsk_demod.py`（HDLC・PLL・トーン検出・診断ログ一式）は、
  アプリのどこからも呼ばれなくなったため削除
- `tests/test_aprs_engine.py`をDirewolf経由方式のみを前提としたテストに更新

**結果**: 2026-09-13、ユーザーの実受信試験で1200bps・9600bpsとも問題なくデコード
できることを確認。この時点でこのセッション全体を通じて追加していた一時的診断ログ
（`afsk_audio_demod.py`・`direwolf.py`・`engine.py`・`g3ruh_demod.py`の`TEMPORARY
diagnostic`マーク付きログ）はすべて削除した（恒常的な監視用ログ——キュー溢れ検出・
stdin書き込み失敗・KISS接続断など——は残している）。

**教訓**: 実際の無線機＋サウンドカード経由で確実に動作している既存の実装（この場合
Direwolf本家のAFSKデコーダー）がある場合、SDR側で同じプロトコルを自前のPythonで
再実装しようとする前に、まず「無線機側で動いているものと同じソフトウェアに、
正しい入力を渡す」設計を検討すべきだった。今回は約1日半にわたる自前DSP実装の
デバッグ（PLL・HDLC・DC除去・間引き順序・帯域通過フィルタ仮説など多数の修正）の
末にこの結論に至ったが、後から振り返ると9600bps G3RUHの実装（同じ「Direwolfに
正しい音声を渡す」方式）が最初から存在し、かつ実績もあったため、より早い段階で
同じ方式への統一を検討する余地があった。

**未解決の課題（オフライン検証の限界）**: この修正をユーザーの実受信より前に自力で
検証しようと、合成音声を実際のDirewolfサブプロセスへ`ADEVICE stdin stdout`経由で
直接流し込むテストスクリプトを試みたが、ゼロ交差法で正しいと確認済みの理想的な
Bell202音声ですら一度もデコードできず、原因を特定できないまま終わった（8回繰り返し
配信・実時間ペースでの分割書き込みなど複数のバリエーションを試したが全滅）。
一方、9600bps G3RUHは同じ`ADEVICE stdin stdout`方式で実際にライブ動作が確認済みで
あるため、これは仕組み自体の欠陥ではなく即席スクリプト側の未発見の設定ミスである
可能性が高いと判断し、それ以上の追求を保留した。同種のオフライン検証を今後試みる際は
この制約を踏まえること。

---

### Telemetry タブ設計（v0.2.0 目標・APRS と同時実装）

#### 概要

AX.25 フレームを受信し、衛星ごとのフォーマット定義に従ってテレメトリー値を表示する。
APRS とはアプリ層が異なるが、物理層・データリンク層（Bell 202 AFSK + AX.25）は共通のため
APRS の復調パイプラインを流用する。

**メニュー位置**: `Communications > Telemetry`（APRS の次）

#### 対応範囲（v0.2.0）

| 対応 | 内容 |
|---|---|
| ✅ | 1200 baud Bell 202 AFSK 衛星（AX.25） |
| ✅ | APRS 形式ペイロード（位置・テレメトリー） |
| ✅ | JSON 定義ファイルによる独自バイナリ形式の解釈 |
| ✅ | 定義なし衛星の生 hex 表示 |
| ❌ | 9600 baud G3RUH FSK（後回し） |
| ✅ | gr-satellites 連携（2026-06-30 完了、macOS向けバンドル配布は2026-07-31追加。詳細は「gr-satellites について」セクション参照） |

#### タブ UI 設計

**開閉**: `Communications > Telemetry` クリックで開く。× で閉じる（非常駐・APRS と同じ）

**衛星・トランスポンダー選択**: Radio Control タブで選択中のものを自動参照（APRS と共通）

**レイアウト:**
```
┌─ Telemetry ────────────────────────────────────── × ┐
│ Satellite: JO-97 (43803)   Input: SDR (HackRF One)   │
├──────────────────────────────────────────────────────┤
│ 受信ログ                                              │
│  14:23:01  JO-97  battery_v: 3.82V  temp_c: 24.1°C  │
│  14:22:45  JO-97  [raw] A3 F2 00 1B 44 ...           │
├──────────────────────────────────────────────────────┤
│ [Export CSV...]                  Frames: 18 received │
└──────────────────────────────────────────────────────┘
```

**エクスポート**: CSV 形式（フィールドが衛星ごとに異なるため ADIF より CSV が適切）
ファイル名: `telemetry_{衛星名}_{YYYYMMDD}.csv`

#### フォーマット定義ファイル（JSON）

`src/data/telemetry_formats/{norad_cat_id}.json` に衛星ごとに配置。
アプリ同梱で主要 1200 baud アマチュア衛星を順次追加していく。

```json
{
  "norad": 43803,
  "name": "JO-97",
  "callsign": "JO-97",
  "modulation": "AFSK1200",
  "ax25_pid": "0xF0",
  "fields": [
    {"name": "battery_v",  "offset": 0, "length": 2,
     "type": "uint16_be", "scale": 0.001, "unit": "V"},
    {"name": "temp_c",     "offset": 2, "length": 2,
     "type": "int16_be",  "scale": 0.1,  "unit": "°C"},
    {"name": "tx_power_mw","offset": 4, "length": 2,
     "type": "uint16_be", "scale": 1.0,  "unit": "mW"}
  ]
}
```

**フィールド型一覧**: `uint8`, `int8`, `uint16_be`, `uint16_le`, `int16_be`, `int16_le`,
`uint32_be`, `float32_be`, `ascii`

定義ファイルがない衛星は AX.25 フレームのコールサイン・ペイロードを生 hex で表示する。

#### データ永続化

```sql
CREATE TABLE telemetry_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    received_at   DATETIME NOT NULL,
    norad_cat_id  INTEGER,
    callsign      TEXT NOT NULL,
    raw_hex       TEXT NOT NULL,
    parsed_json   TEXT,          -- JSON 定義でデコードした値（JSON 文字列）
    signal_db     REAL           -- 受信時の信号強度（取得できれば）
);
```

#### 入力ソース自動切替（APRS と同じルール）

| Rig Control の状態 | Telemetry 入力ソース |
|---|---|
| SDR Connect | SDR（Python 復調・受信専用） |
| Rig Connect（Sound Card 設定済み） | サウンドカード + Direwolf |
| どちらも未接続 | タブを開かない |

#### 復調パイプライン共有

APRS と Telemetry は同じ Bell 202 AFSK 復調器・AX.25 デコーダーを共用する。
両タブが同時に開かれている場合、復調器は一つだけ起動しフレームを両方に配信する
（pub/sub パターン）。

---

### FT4 機能設計（feature/communications 実装済み・2026-06-13）

#### 概要

衛星経由の FT4 QSO を WSJT-X を起動せずに行う。コーデックに **ft8_lib**（C ライブラリ、
kgoba 実装、GPL2 互換）を採用し、シンプルな QSO フローに特化した UI を提供する。

**ft8_lib CI バンドルビルドは v0.2.0 タグを打つ時に Direwolf と同時実施する**（現時点では
ローカルで手動ビルドした `libft8.so` を `~/.local/share/fbsat59/ft8lib/` に配置すれば動作）。

**重要**: FT4 の**送信（QSO）にはリグ（トランシーバー）が必須**。**受信のみなら SDR 単体で可能**（2026-09-19 以降。下記「SDR 経由の FT4 受信」参照。それ以前は SDR 入力の選択肢があっても実際にはデコードできなかった）。

#### SDR 経由の FT4 受信（2026-09-19 修正）

**症状/原因**: FT4 タブに SDR 入力（`rx_source == "sdr"`）の選択肢があったが、SDR では
**一度もデコードできなかった**。`_on_sdr_audio_chunk()` が SDR パイプラインの
`audio_ready`（公称48 kHz）を**そのまま**受信バッファへ入れており、(1) FT4 デコーダー
（libft4wsjt）は12 kHzを要求し「リサンプルは呼び出し側の責任」（`wsjt_decoder.decode_audio`
は12 kHz以外だと即 `[]`）なのに48→12 kHz変換が無く（サウンドカード経路は共有入力管理が
変換していた）、音は4倍に間延びして1周期の先頭1.5秒分しか入らなかった、(2) さらに
`Demodulator` の音声は実際のレートが48 kHzではなく（250 kS/sのUSBで62.5 kHz。同日別途
修正）、(3) SDR ControlのUSB復調は音を周波数のまま出さず**SSB帯域幅の半分（1350 Hz）だけ
下へずらす**（2000 Hzの信号が650 Hz。実数部を取るため下半分は鏡像にもなる。**この復調自体も同日中に修正済み**で、現在はUSB/LSBとも本物のSSBとして音程が保たれる。[sdr.md](sdr.md)「SSB(USB/LSB)復調が本物の SSB になっていなかった」参照。FT4は12 kHz要求などがあるため専用経路のまま）。
FT4 は音声トーンが「ダイヤル周波数からの真のオーディオ周波数」にあることが前提なので、
たとえ(1)(2)を直してもこの復調は使えない。

**修正**: FT4 タブは復調済み音声ではなく**SDRのI/Q**（`SDRPipeline.subscribe()`、Doppler
補正後なので0 Hz＝同調したダイヤル周波数）を直接受け取り、専用に12 kHzのUSB音声へ変換する
（`src/sdr/usb_audio.py` の `UsbAudio12k` / `SdrUsbAudioTap`）:
I/Q →（多段のアンチエイリアス＋間引きで約50 kS/s）→ −1750 Hzミックス＋複素LPF（±1.9 kHz）
で**上側波帯だけ**（0〜約3.5 kHz。反対側波帯は除去）→ 12 kHzへ厳密リサンプル →
+1750 Hzミックスして実数部を取る。トーンは真の周波数（1000 Hz→1000 Hz）で出る。全フィルタ・
オシレータ・リサンプラは状態をブロック間で引き継ぐ。SDRの利得に依らないよう、平均電力を
一定にする遅いAGC（時定数4秒）を後段に入れている。処理は専用スレッドで、パイプラインの
読み出しループは止めない（追いつかなければブロックを捨てる）。

**検証**（合成した実際のFT4送信をSDRのI/Q〔解析信号を250 kS/sへ〕にして通す）:
- 修正前の経路（`Demodulator` USB → そのまま）: 雑音無しでも**デコード0**
- 新経路: 400 / 1500 / 2800 Hz のいずれもデコード成功。SNR（2500 Hz換算）0〜−14 dBで4メッセージ
  ×3雑音の12通りを試し、**12/12（−14 dBでも。直接12 kHz音声の基準は10/12）**。SDRの
  サンプルレート 250 k / 960 k / 1.024 M / 2.4 MS/sのいずれも成功。つまりサウンドカード
  経由と同等の感度
- 実機（実SDR＋実際のFT4衛星信号）での確認は**未実施**

副産物: SDRパイプラインを再生用の疑似デバイス（IQ録音の再生、`docs/sdr.md`）に差し替えても
同じ経路が働くので、録音したIQからFT4をデコードすることもできる。Q65タブも同じ構造
（`SAMPLE_RATE=12000`・SDR音声を変換せず投入）で同じ欠陥を持つが、**今回は未対応**。
テスト: `tests/test_usb_audio.py`（レート・周波数の真値・反対側波帯除去・ブロック非依存・
レベル正規化・タップのスレッド動作・FT4のI/Qエンドツーエンド〔ライブラリ無しならskip〕）、
`tests/test_ft4_sdr_source.py`（FT4タブの接続/切断と12 kHzでの受信バッファへの到達）。

#### バックエンド: ft8_lib

| 選択肢 | 採否 | 理由 |
|---|---|---|
| WSJT-X UDP プロトコル経由 | ❌ | ヘッドレスモードなし。X11 依存 |
| ft8_lib（C ライブラリ ctypes） | ✅ **採用** | WSJT-X 由来コーデック・自前 UI に完全統合可能 |
| Python 純実装（pyft8 等） | ❌ | 精度・速度に不安 |

**ft8_lib バンドル方針**（Hamlib・Direwolf と同じ方式）:
- 開発環境: ローカルビルドした `libft8.so` をユーザーディレクトリに配置して ctypes でロード
- 配布: CI でソースビルドし GitHub Releases にアップロード（`.github/workflows/build-ft8lib.yml` — **実装済み 2026-06-26**）
  - `ft8lib-linux-x86_64.tar.gz` / `ft8lib-windows-x86_64.zip` / `ft8lib-macos-{arch}.tar.gz`
  - `ft8lib-bundle` プレリリースタグに自動アップロード（毎月曜 11:00 UTC、または手動 `force_build=true`）
- `Help > ft8lib Installation…` ダイアログ: `src/ui/ft8lib_dialog.py` — **実装済み 2026-06-26**
  - 現在のインストール状況（パス・バージョン・ソース）を表示
  - 「Download & Install」ボタンで `ft8lib-bundle` リリースから自動取得・展開・インストール
  - 手動ビルド手順を QTextBrowser で表示（インストール済み時は非表示）
- ユーザーインストール先:
  ```
  Linux:   ~/.local/share/fbsat59/ft8lib/
  macOS:   ~/Library/Application Support/fbsat59/ft8lib/
  Windows: %APPDATA%/fbsat59/ft8lib/
  ```

#### ft8_lib ローカルビルド手順（Linux・開発環境用）

```bash
mkdir -p ~/src && cd ~/src
git clone https://github.com/kgoba/ft8_lib.git
cd ft8_lib

# -fPIC を付けて全ファイルをコンパイル（shared library に必須）
make clean
make -j$(nproc) CFLAGS="-O3 -DHAVE_STPCPY -I. -fPIC"

# FFT オブジェクトファイルを含めて .so を生成
gcc -shared -fPIC -o libft8.so \
  .build/ft8/constants.o .build/ft8/crc.o .build/ft8/decode.o \
  .build/ft8/encode.o .build/ft8/ldpc.o .build/ft8/message.o .build/ft8/text.o \
  .build/common/audio.o .build/common/monitor.o .build/common/wave.o \
  .build/fft/kiss_fft.o .build/fft/kiss_fftr.o

mkdir -p ~/.local/share/fbsat59/ft8lib/
cp libft8.so ~/.local/share/fbsat59/ft8lib/
```

**重要な落とし穴（2026-06-13 確認）**:

| 問題 | 原因 | 対処 |
|---|---|---|
| `relocation R_X86_64_PC32 ... can not be used when making a shared object` | `-fPIC` なしでコンパイルされたオブジェクトファイルを `.so` に使おうとした | `make clean` してから `CFLAGS="-O3 -DHAVE_STPCPY -I. -fPIC"` で再ビルド |
| `undefined symbol: kiss_fftr` | FFT オブジェクトが `.so` に含まれていない | `gcc -shared` に `.build/fft/kiss_fft.o .build/fft/kiss_fftr.o` を追加 |
| このリポジトリに `CMakeLists.txt` は存在しない | Makefile ベースのビルドシステム | `cmake` ではなく `make` を使う |

#### ft8_lib API バージョンについて（重要）

`kgoba/ft8_lib` は **現在の main ブランチ** と **旧バージョン** で API が異なる。
`codec.py` は**現在の main ブランチの API** に対応している。

| 関数 | 旧 API（非対応） | 現 API（対応済み） |
|---|---|---|
| メッセージエンコード | `pack77(text, payload)` | `ftx_message_encode(msg, NULL, text)` |
| トーン生成（FT4） | `genft4(payload, tones)` | `ft4_encode(payload, tones)` |
| 候補検出 | `ft8_find_sync(wf, ...)` | `ftx_find_candidates(wf, ...)` |
| デコード | `ft8_decode(wf, cand, ...)` | `ftx_decode_candidate(wf, cand, ...)` |
| テキスト変換 | `unpack77(payload, text)` | `ftx_message_decode(msg, NULL, text, NULL)` |

CI ビルド時は `git clone` で最新 main を取得すれば問題ない。
旧 API のヘッダー（`pack77` 等）が見えるバージョンを使わないこと。

ウォーターフォールの `mag` フィールドは `uint8_t` 型で、
値 = `clamp((dB + 120.0) * 2.0, 0, 255)`（`WF_ELEM_T = uint8_t` の場合）。
`WATERFALL_USE_PHASE` マクロが未定義の場合は常に `uint8_t`（デフォルト）。

#### ウォーターフォール計算 — time/frequency オーバーサンプリング必須（2026-07-03 確定）

`compute_waterfall()`（`src/comms/ft4/codec.py`）は、本家 `kgoba/ft8_lib` の
`common/monitor.c` の `monitor_process()` を忠実に再現する必要がある。
当初の実装は 576 サンプル（1シンボル＝48ms）ごとに重ならない FFT を1回だけ計算し
`time_osr=1, freq_osr=1` として `ftx_find_candidates()` に渡していたが、これは
**信号強度に関係なくほぼ確実に同期検出に失敗する**（相手局の送信開始タイミングは
こちらの録音バッファ境界とは無関係にランダムな位相を持つため、48ms 単位の粗い窓では
シンボル境界がずれた分だけ2シンボル分の音が混ざり、Costas 同期相関が取れない）。

**正しい実装**（`_WF_TIME_OSR = 2`, `_WF_FREQ_OSR = 2` — 本家デモデコーダー
`demo/decode_ft8.c` の `kTime_osr`/`kFreq_osr` と同じ値）:

- `block_size = FT4_SAMPLES_PER_SYM`（576）、`subblock_size = block_size // time_osr`、
  `nfft = block_size * freq_osr`
- 解析窓は `nfft` サンプル長で、`subblock_size` ずつスライドさせながら計算する
  （`monitor_process()` の `last_frame` スライディングウィンドウと等価）
- 窓関数は `np.hanning()`（対称型）ではなく、本家と同じ周期的 Hann窓
  `window[i] = (2/nfft) * sin(π·i/nfft)^2` を使うこと。対称型窓を使うと
  time_osr/freq_osr を入れても正しく同期しない
- `mag` 配列は `(num_blocks, time_osr, freq_osr, num_bins)` の順で連続配置し、
  `ftx_waterfall_t.block_stride = time_osr * freq_osr * num_bins` を正しく設定する
  （`ft8/decode.c` の `get_cand_mag()` のインデックス計算式 `((time_offset*time_osr+time_sub)*freq_osr+freq_sub)*num_bins+freq_offset` と一致させること）

**検証方法**: 自己エンコード→デコードのラウンドトリップで、シンボル境界に整合しない
任意のオフセット（例: 0.123s, 0.4567s）に信号を配置してデコードできるかを確認する
（`tests/test_ft4_codec.py`）。`time_osr=1` の旧実装ではオフセット 0.0s（完全整合）を
含む全ケースで失敗することを確認済み。

**SNR（dB表示）**: ft8_lib には真のSNR計算 API が無い。本家デモデコーダーも
`cand->score * 0.5f`（`// TODO: compute better approximation of SNR` とコメントあり）
という粗い近似を使っているため、本実装もこれに倣い `candidates[i].score * 0.5` を使用する
（以前は `0.0` にハードコードされており、常に表示が +0 dB になるバグがあった。2026-07-03 修正）。

#### ディレクトリ構成

```
src/
├── comms/
│   ├── ft4/
│   │   ├── __init__.py
│   │   ├── codec.py        # Ft4Codec — ft8_lib ctypes ラッパー（エンコード・デコード）。RXはwsjt_decoder優先・ft8_libフォールバック
│   │   ├── wsjt_decoder.py # Ft4WsjtDecoder — libft4wsjt ctypes ラッパー（WSJT-X本家3パスRXデコード）
│   │   ├── scheduler.py    # Ft4Scheduler — 6秒周期タイミング管理
│   │   └── qso.py          # Ft4QsoState — QSO ステートマシン
├── ui/
│   ├── ft4_tab.py          # Ft4Tab — Communications > FT4 タブ
│   └── ft4wsjt_dialog.py   # Ft4WsjtDialog — Help > FT4 Enhanced Decoder Installation…
```

#### 対応構成（音声入力ソース）

| 構成 | TX | RX | 用途 |
|---|---|---|---|
| **リグ + サウンドカード**（標準・必須） | リグ AF IN → sounddevice OUT | sounddevice IN ← リグ AF OUT | 一般的な衛星 QSO |
| **リグ 1（TX）+ SDR（RX）** | Rig 1 AF IN → sounddevice OUT | SDR audio_ready → デコード | 高感度受信が必要な場合 |
| SDR のみ | ❌ 不可 | — | TX できないため無効 |

**タブを開く条件**（実装確定・2026-07-03）: `Communications > FT4` は Rig の接続状態に
関わらず常に開く（`_on_open_ft4()` にゲート条件は無い）。**受信はRigの接続状態と無関係に
動作する**ため（音声取り込みは Sound Card 設定のデバイスのみを見ており、Rig の CAT 接続は
参照しない）、タブを開いた瞬間に自動でRXスケジューラーが起動し、Sound Card さえ設定済みなら
Rig 未接続でも即座にデコードが始まる。送信（PTT）だけは Rig 1 の接続が必須で、
未接続のまま送信しようとすると `set_ptt()` の戻り値をチェックして
「PTT command failed — check Rig 1 connection」を表示する（後述）。

**Input バナーの意味に注意**: タブ上部の「Input: Rig connected」/「Input: Rig not connected」
は **Rig 1 の CAT 接続状態のみ**を示し、サウンドカードの音声取り込み状態とは無関係。
赤（Rig not connected）でも音声は正常に取れていることがあるので、実際にデコードできるか
どうかの判断材料にはならない。

**RX ソース切り替え（タブ内 UI）**:
```
RX Input:  ● Rig Soundcard  ○ SDR (HackRF One)  ← SDR 接続時のみ SDR を選択可
```

**RXの自動開始**（2026-07-03 確定）: `Ft4Tab.__init__()` の末尾で
`self._start_scheduler(tx_even=True)` を無条件に呼び、CQ ボタンや TX Enable を
一度も押さなくても受信スケジューラーが動き出すようにしている。以前は
`_start_scheduler()` が CQ ボタン・TX Enable トグル・デコード行ダブルクリックからしか
呼ばれず、タブを開いて音声を入力するだけでは何もデコードされない、という分かりにくい
挙動だった。送信は `_tx_enabled` フラグで別途ガードされているため、この自動開始で
勝手に送信されることはない。

**TX Slot（Even/Odd）手動選択**（2026-07-03 実装）: Transmit 欄に
「TX Slot: Auto / Even / Odd」コンボボックスがある。デフォルト（Auto）は従来通り
CQ ボタン押下・TX Enable オン時点の6秒スロットで送信するが、Even/Odd を明示指定すると
そのスロットで固定送信できる。デコード行への応答（相手の逆スロットで送るプロトコル上の
制約がある）はこの設定の対象外で常に自動。`_resolve_tx_even()` が判定ロジックを持つ。
設定は `ft4_settings` の `tx_slot_mode` キーで永続化。

#### タブ UI 設計

```
┌─ FT4 ──────────────────────────────────────────────────── × ┐
│ My Call: [JF9SOM]  Grid: [PM86]                              │
│ RX Input: ● Rig Soundcard  ○ SDR (SDR接続時のみ有効)         │
│ Period: ● TX  ○ RX   ⏱ 00:04 / 06   [▶ TX Enable] [■ Halt] │
├──────────────────────────────────────────────────────────────┤
│ Decoded Messages                                             │
│  UTC    dB    DT    Hz    Message                            │
│  14:23  -12  +0.2   512   CQ JA1XYZ PM95    ← クリックで応答 │
│  14:23  -18   0.0   489   JF9SOM JA1XYZ -03                 │
│  14:24   -8  +0.1   512   JF9SOM JA1XYZ R-05                │
├──────────────────────────────────────────────────────────────┤
│ TX: [JF9SOM JA1XYZ -05                ]  [Generate ▼]       │
│ [CQ]  [RST]  [R+RST]  [RR73]  [73]  [Free…]                │
├──────────────────────────────────────────────────────────────┤
│ Active QSO: JA1XYZ  Sent: -05  Rcvd: -03  [Log QSO] [Clear]│
│ Status: Waiting next TX period…                              │
└──────────────────────────────────────────────────────────────┘
```

**省略する機能**（WSJT-X との差分）:
- Band Activity 一覧（複数周波数同時デコード）→ 1 周波数のみ
- コンテストモード・レート表示
- JTAlert / HamLog 連携（ADIF エクスポートで代替）
- Waterfall スペクトラム（SDR Control タブのスペクトラムを参照）
- FT8（15 秒周期）→ 将来対応。衛星パスが短いため FT4 優先

#### QSO ステートマシン（Ft4QsoState）

```
IDLE
  │ CQ ボタン押下 or デコード結果クリック
  ▼
CALLING  → TX: "CQ JF9SOM PM86"
  │ 相手コールサインを含む応答を受信
  ▼
EXCHANGE → TX: "JA1XYZ JF9SOM -05"
  │ "R-XX" を受信（R+RST 確認）
  ▼
CONFIRM  → TX: "JA1XYZ JF9SOM RR73"
  │ "73" 受信 or [Log QSO] 手動ボタン
  ▼
LOGGED → IDLE
```

- **TX Enable ON 時**: 各ステートで次の TX メッセージを自動生成・送信（自動シーケンス）
- **Halt TX**: 即時停止。次の RX 周期を待つ
- **Free text**: 任意メッセージを 1 回だけ送信（ステートマシンをバイパス）
- **クリックで応答**: デコード行をクリックするとその局の callsign を自動設定し EXCHANGE へ遷移

#### 時間管理（Ft4Scheduler）

FT4 は **6 秒周期**（UTC の偶数秒が一方、奇数秒がもう一方の TX スロット）。

| 時刻 (秒内) | 動作 |
|---|---|
| 0.0〜0.5s | 前周期音声バッファをデコーダーへ渡す |
| 0.5〜5.5s | TX: sounddevice で FT4 音声を出力（PTT ON → 音声 → PTT OFF） |
| 5.5〜6.0s | 次周期の TX メッセージを準備 |

- タイミング基準: `time.time()` UTC 秒（NTP 同期前提、0.5s 以内の精度で十分）
- TX/RX スロット割り当て:
  - CQ 局は偶数スロット TX → 奇数スロット RX
  - 応答局は奇数スロット TX → 偶数スロット RX（デコード結果クリック時に自動決定）
- `Ft4Scheduler` は `QTimer`（1秒間隔）で駆動。精度が必要な TX 開始は `time.sleep()` で微調整

#### PTT・ドップラー制御

APRS と同じパターンを使用:
- PTT ON: `RigController.set_ptt(True, freeze_doppler=False)` — FT4 の TX は約 5.2 秒と
  VFO を止めておくには長すぎるため、APRS 等の短いパケット送信と異なり Doppler は凍結せず
  TX 中も追尾を継続する（GitHub Issue #16）
- 音声送出: sounddevice で FT4 エンコード済み音声を再生（約 5.2 秒）
- PTT OFF: `RigController.set_ptt(False)`

**訂正（2026-09-29）**: 旧版のこの節には「5秒間のドップラー変化は数Hzで無視できる」と
記載していたが、実測された RS-44 のドップラー変化率（6〜8 Hz/s）だと 5.2 秒のバーストで
約30〜40Hz のずれが生じ得り、この想定は誤りだった。さらに FT-991 は TX 中の CAT 周波数
書き込みを無視するため、TX 中は VFO が完全に凍結され、上記の「Doppler は凍結せず追尾を
継続する」という設計意図もこの機種では実質的に機能していなかった。TX 音声トーン周波数側で
残差を継続的に補正する仕組みを追加済み——詳細は [docs/hamlib.md](hamlib.md)
「FT4 送信中ドップラー残差補正」参照。

**`_TxWorker` のエラー通知**（2026-07-03 確定）: `set_ptt(True)` の戻り値を必ずチェックし、
`False`（Rig 未接続・CAT失敗等）が返った場合は音声を再生せず
`error` シグナルで「PTT command failed — check Rig 1 connection」を通知して即座に終了する。
**`error` と `finished` シグナルは必ずどちらか一方だけを発行する**（両方発行すると、
`finished` ハンドラーの「TX done」表示が `error` ハンドラーの表示を直後に上書きしてしまい、
失敗が画面上まったく見えなくなるため）。この2つは以前 `finally` ブロックで
`finished` を無条件発行していたために両方発行されるバグがあった。

**TX Enable 成功時のステータス表示**: `_on_tx_enable_toggled(True)` が成功パスで
「TX enabled — waiting for next period」を表示する。以前はここでステータス欄を
一切更新しておらず、過去に表示された「TX halted」等の文言がそのまま残り続けて
TX Enable が実際に効いているのか画面から判断できないという問題があった。

#### CQ 応答時のコールサイン抽出（2026-07-03 確定）

デコード行のダブルクリック応答は、`_parse_cq_call_grid()`（`src/ui/ft4_tab.py`）で
末尾の単語が Maidenhead グリッド形式（`^[A-R]{2}[0-9]{2}$`）にマッチするかどうかを見て
コールサインとグリッドを抽出する。単純に「CQの直後の単語＝コールサイン」とすると、
"CQ WWA BI4SSB QM86" のような修飾子付き directed CQ（コンテスト/DX等のキーワードが
コールサインの前に入る）でキーワード側を誤って相手コールサインとして扱ってしまう。
グリッドにマッチする末尾の単語の**直前**の単語を常にコールサインとすることで、
修飾子の有無・グリッドの有無に関わらず正しく抽出できる。

#### 周波数設定

Radio Control で選択したトランスポンダーの周波数を使用（Doppler 補正済み）。
FT4 用トランスポンダーは `community_transmitters.json` にすでに登録済み:
| 衛星 | DL | UL | Mode |
|---|---|---|---|
| RS-44 (44909) | 435.612 MHz | 145.9906 MHz | FT4 |
| JO-97 (43803) | 145.857 MHz | 435.118 MHz | FT4 |
| MO-122 (60209) | 435.812 MHz | 145.938 MHz | FT4 |

Radio Control でこれらのトランスポンダーを選択時、FT4 タブを自動オープン（SSTV と同じ連動）。

#### データ永続化

```sql
CREATE TABLE ft4_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    qso_date      TEXT NOT NULL,    -- YYYYMMDD UTC
    time_on       TEXT NOT NULL,    -- HHMMSS UTC (QSO 開始)
    time_off      TEXT,             -- HHMMSS UTC (QSO 終了)
    call          TEXT NOT NULL,    -- 相手コールサイン
    gridsquare    TEXT,             -- 相手グリッドロケーター
    rst_sent      TEXT,             -- 送信シグナルレポート（-05 等）
    rst_rcvd      TEXT,             -- 受信シグナルレポート
    freq_hz       INTEGER,          -- 使用周波数（DL Hz）
    norad_cat_id  INTEGER,          -- 使用衛星
    sat_name      TEXT              -- 衛星名
);
```

ADIF エクスポート対応（APRS と同形式）:
`PROP_MODE=SAT`, `SAT_NAME={衛星名}`, `MODE=FT4`

#### 既存コンポーネントとの統合

| 機能 | 使用する既存コンポーネント |
|---|---|
| 音声入力（RX） | `SstvTab._connect_audio_source()` と同パターン |
| 音声出力（TX） | sounddevice.play()（Direwolf 不要） |
| PTT 制御 | `RigController.set_ptt()` ← APRS と同一 |
| Doppler 凍結 | `_ptt_active` フラグ ← APRS と同一 |
| グリッドロケーター | `LocationManager.load_saved()` から自動取得 |
| Sound Card 設定 | Rig Settings > Sound Card タブ（APRS と共用） |
| SDR RX | `SDRPipeline.audio_ready` Signal（構成 B の場合） |

### 共有サウンドカードアクセス設計（src/comms/audio_device_manager.py・2026-07-01 実装済み）

#### 背景

CW Decoder・SSTV/SSDV・FT4・Q65・APRS(Direwolf) は同時に複数タブを開ける非常駐タブであり、
いずれも Rig Settings > Sound Card で設定した **同一の** `input_device_index` /
`output_device_index` を参照する。各タブが個別に `sounddevice.InputStream()` /
`sd.play()` を直接呼ぶと、ALSA `hw:` デバイスのように二重オープンを拒否するデバイスでは
2つ目のタブがエラーになる。`AudioDeviceManager`（プロセス全体で1つのシングルトン）が
この共有アクセスを仲介する。

#### 設計方針：RXは共有・TXは排他

| 方向 | 方式 | 理由 |
|---|---|---|
| RX（入力） | **pub/sub 共有**：実ストリームはデバイス1つにつき1本だけ開き、購読者全員へファンアウト配信 | CW Decoder と SSTV を同時に開いて同じ受信音声を両方で見る、という使い方が正当なユースケースのため |
| TX（出力） | **排他ロック**：1タブのみが所有権を取得できる | 2タブが同時に送信すると音声が混ざって送信されてしまい、共有する意味がないため |

RX 共有ストリームは常に `_HW_SAMPLE_RATE = 48000` Hz で実デバイスを開き、各購読者が要求した
サンプルレートへ都度リサンプリングして配信する（`_resample()`）：
- 整数比・非整数比を問わず常に `scipy.signal.resample_poly`（アンチエイリアシングFIR内蔵）を使用。
  利用不可時は `np.interp` による線形補間フォールバック（CLAUDE.md 記載のオプショナルインポート
  パターンに準拠し `type: ignore` 不要）

**2026-07-05までのバグ（修正済み）**: 整数比（48000→3200, 48000→12000等）はフィルタなしの
単純デシメーション（`chunk[::N]`）を使っていた。6kHz以上のノイズが復号帯域に直接折り返し、
FT4の復号帯域（200–3000Hz）で約6dBノイズフロアが悪化するバグで、FT4の実運用デコード数が
WSJT-X本体に対し大きく劣る原因になっていた。詳細と修正コミット（`c0f92a1`）は前述「FT4 拡張
デコーダー — libft4wsjt」セクション内「実運用でデコード数が伸びなかった問題の原因調査」を参照。

#### 起動直後の入力レベル低下・自己修復（settle-reopen, 2026-07-03 確定）

Linux/PipeWire環境で、一部のリグ用USBサウンドカード（FT-991Aで確認。FTX-1Fでは未確認）は、
共有ストリームを最初に開いた直後だけ音声レベルが異常に低く、Rig Settings > Sound Cardの
「Refresh Devices」を押す（副作用で入力デバイスコンボが再構築され `_on_input_device_changed()`
経由でメーター用ストリームが開き直る）と正常なレベルに戻る、という現象が確認された。
原因は特定できていない（USBオーディオコーデックのウォームアップ、PipeWireのルーティング
安定化待ちなどが候補）が、**「一度閉じて開き直す」だけで直る**ことは確認済み。

これを毎回手動で行わずに済むよう、`_SharedInputStream._open()` は最初に開いてから
`_REOPEN_SETTLE_DELAY_S`（1.5秒）後、バックグラウンドで一度だけ内部の `sd.InputStream` を
閉じて開き直す（PipeWireへのピン留めも再実行）。購読者（FT4・CW Decoder・SSTV・Rig Settings
のレベルメーター等、すべて同じ `AudioDeviceManager` 経由）からは pub/sub インターフェースしか
見えないため、この開き直しは完全に透過的——Rig Settings の Sound Card タブを一度も開かなくても、
FT4 タブを開いて自動RX開始するだけで恩恵を受けられる。

- 全購読者が開き直し前に離脱していた場合は何もしない（死んだストリームを復活させない）
- 開き直し後の `_open(schedule_settle_reopen=False)` は再度タイマーを仕込まない
  （無限に開閉を繰り返さないためのガード）

**Linux 限定にガード（2026-09-06 確定）**: この settle-reopen は当初プラットフォーム
分岐なしで全 OS で実行していたが、macOS + 汎用「USB Audio CODEC」（安価なリグ I/F
チップ）環境で、**close → 即 reopen した側のストリームが完全な無音（全サンプル 0.0）を
返し続ける**という逆効果が実機で確認された（CW デコーダーのレベルが永続的に
`-200.0 dB`＝ビット単位の無音。一方 Rig Settings のレベルメーターは
`_SharedInputStream` を通さず独自に `sd.InputStream` を開くため reopen されず
`-33 dBFS` と正常に振れており、この非対称性が切り分けの決め手になった）。
元々この現象自体が Linux/PipeWire 固有（PipeWire のルーティング安定化待ちが有力な
仮説）で、macOS/CoreAudio には対応する必要がないため、`_settle_reopen_supported()`
（`sys.platform == "linux"` を返す）を新設し、`_open()` のタイマー起動を
`if schedule_settle_reopen and _settle_reopen_supported():` にガードした。
テスト（`TestSettleReopen`）は reopen 挙動を検証する3ケースで
`_settle_reopen_supported` を `True` に monkeypatch し全 CI プラットフォームで
同じ結果になるようにし、非対応プラットフォームで reopen が仕込まれないことを
確認する `test_no_reopen_when_platform_unsupported` を追加した。

#### API（`AudioDeviceManager` / `get_audio_device_manager()`）

```python
mgr = get_audio_device_manager()

# RX — 共有（owner文字列は各タブ固有の識別名。再度呼ぶとコールバック/レートを更新するだけ）
mgr.acquire_input(owner: str, device: int | None, samplerate: int, callback) -> None
mgr.release_input(owner: str, device: int | None) -> None  # 最後の購読者が抜けたときのみ実ストリームを close

# TX — 排他ロック
mgr.acquire_output(owner: str, device: int | None) -> bool   # True=取得成功(または既に自分が保持) / False=他タブが使用中
mgr.release_output(owner: str, device: int | None) -> None
mgr.output_owner(device: int | None) -> str | None            # エラーメッセージ組み立て用
```

`device=None`（システムデフォルト出力を使う Q65 の TX など）も有効なキーとして扱う。

**注入（feed）— 録音の再生を RX 購読者へ入力する（2026-09-28、Radio Control の「Feed to tabs」）**:

```python
mgr.begin_feed(device, keep_live_owner: str | None = None) -> None  # 実入力を止め、feed() の音声だけを配る（ネスト可）
mgr.feed(device, chunk: mono float32, samplerate: int, exclude_owner: str | None = None) -> None
mgr.end_feed(device) -> None                                       # カウントが 0 になったら実入力が復帰
```

Radio Control の再生（`comms/audio_player.AudioFilePlayer`）が、`DeviceFeedSink`（begin/push/end）を通じて
Sound Card 入力デバイスの購読者（APRS/SSTV/CW/FT4/AX100 Digi）へ再生音を実時間で流し込む。
`_SharedInputStream._on_audio()` は feed 中、`keep_live_owner`（= REC 中の Radio Control 自身。ファイルの音を
録音に混ぜないため）以外へ実入力を配らない。`AudioFilePlayer` は音声コールバックをブロックしないよう、
有界キュー＋専用スレッド（`_FeedSession`）で sink へ渡し、デコーダーが遅れたらブロックを捨てる。
**対象は Sound Card 入力で受信するタブのみ**（SDR モードの `audio_ready` 経路には届かない）。
FT4/Q65 は UTC の周期枠に同期するため、任意の時刻に再生した録音は枠がずれてデコードできない可能性が高い。

#### 各タブでの利用箇所

| タブ / モジュール | owner 文字列 | RX | TX |
|---|---|---|---|
| CW Decoder (`src/ui/cw_tab.py`) | `"CW Decoder"` | ✅ soundcard 選択時 | — （受信専用） |
| SSTV/SSDV (`src/ui/sstv_tab.py`) | `"SSTV/SSDV"` | ✅ soundcard 選択時 | — （受信専用） |
| FT4 (`src/ui/ft4_tab.py`) | `"FT4"` | ✅ RX期間ごとに購読 | ✅ `_TxWorker` が送信直前に取得・送信後に解放 |
| Q65 (`src/ui/q65_tab.py`) | `"Q65"` | — （RXはSDRのみ対応） | ✅ `_transmit_audio()` が送信直前に取得・送信後に解放 |
| APRS/Direwolf (`src/comms/aprs/direwolf.py`) | `"APRS/Direwolf"` | ✅ `AudioBridge` が実行中ずっと購読 | ✅ `DirewolfManager.start()` がブリッジ生存期間全体でロック保持（下記参照） |

**Direwolf が TX ロックをセッション全体で保持する理由**: `ADEVICE stdin stdout` モードの
Direwolf は実際に送信していない間も継続的に stdout へ PCM を書き込むため（内部タイミング
維持のため）、`AudioBridge` は個々の送信バーストごとではなく **開始 (`DirewolfManager.start()`)
から終了 (`stop()`) までロックを保持し続ける**。`out_device` が未設定（`None` 以外の実デバイス
未指定）の場合はロック取得自体を行わない。TXロックが他タブに握られている場合、
`DirewolfManager.start()` は `(False, "Sound card output is in use by ...")` を返し、
`AprsEngine.start_rig()` が既存の `error_occurred` シグナル経由でステータスバーに表示する
（新規UIは追加していない）。

#### 検証状況

- `tests/test_audio_device_manager.py`（35ケース）: フェイクの `sounddevice.InputStream`
  を使い、RXのファンアウト・購読者参照カウント・リサンプリング比率、TXの排他制御（同一owner
  の再取得可・別ownerは拒否・解放後は他ownerが取得可）、settle-reopen（一度だけ開き直る・
  全購読者離脱後は開き直らない・二重に開き直らない）をハードウェア不要で検証済み。
  settle-reopenのテストは `_REOPEN_SETTLE_DELAY_S` を `monkeypatch` で上書きしており、
  デフォルトでは自動フィクスチャで999秒に固定して既存テストへの影響を遮断している
  （実値1.5秒のままだとテスト全体の実行時間内にタイマーが発火し、無関係な後続テストの
  フェイクストリーム数を汚染してしまうため）
- **実機での複数タブ同時使用（例: CW Decoder + SSTV 同時オープン）は未確認**。GUI上に
  「共有中」であることを示す表示は無いため、この機能が正しく動作しているかは目視では
  確認できない。ユニットテストの正しさを信頼する運用とする（2026-07-01、ユーザー判断）

#### RX音声コールバックの診断ログ追加（2026-09-30）

**背景**: RS-44実パス試験（09-30、詳細は[docs/hamlib.md](hamlib.md)「実パス試験で
Directモード中のFT4デコード不能・RX音声フリーズ疑いが発生」参照）で、Directモード中に
「RX音声入力がフリーズし、メーターが動かなくなった」という報告があった。調査したところ、
`_SharedInputStream._on_audio()`（実際のPortAudio入力コールバック）は**PortAudio自身が
渡してくる`status`引数を受け取ってはいるが一切見ておらず**、コールバック自体が本当に
停止した場合を検知する仕組み（ハートビート監視）も皆無だった。TX側（`_TxWorker`の
コールバック、GitHub Issue #26対応）は同種の`status`チェック・呼び出し間隔の監視を
既に持っていたが、RX側の共有入力ストリームには一切移植されていなかった。

**対応（ユーザー承認、動作は変更しない純粋な診断追加）**:
1. **`status`フラグのログ化**: PortAudioがoverrun/underrun等を自己申告したら
   `WARNING`でログ（`AudioDeviceManager: input stream status=...`）
2. **コールバックのハートビート監視**: 前回のコールバックから`_CB_GAP_WARN_S`
   （0.5秒。通常のコールバック間隔は数十ms程度なので、これを超えることはまず無い）
   を超えて間隔が開いたら`WARNING`でログ（`AudioDeviceManager: input callback gap
   ...s -- possible audio stream stall`）。コールバックスレッド自体が停止する
   「本当のフリーズ」を検知できる唯一の方法
3. **RMS/ピークレベルのログ**: `_RMS_LOG_INTERVAL_S`（2秒）ごとに、そのチャンクの
   実効値とピーク値を`INFO`でログ（`AudioDeviceManager: input level rms=... peak=...`）。
   「データは流れているが中身が無音のまま」というケース（アンテナ/リグ側の問題）と、
   コールバック自体の停止を切り分けられる

いずれも`_SharedInputStream`インスタンス（＝デバイスごと）に紐づく軽量な状態
（`_cb_last_time`/`_cb_last_rms_log_time`、いずれもオーディオコールバックスレッドから
のみ触るため排他制御不要）で管理し、ログ出力自体もステータス異常時・ギャップ検出時・
2秒に1回のレベルログのみと頻度を絞っているため、コールバックスレッドへの負荷は
無視できる範囲とした。

次回同じ症状が発生した際は、これらのログと[docs/hamlib.md](hamlib.md)の
`RigDirect FT-991 UL raw FB`タイミングログを突き合わせ、FB書き込みのタイミングと
RXコールバック異常（ギャップ・ステータス・レベル低下）が相関するかを確認できる。

### CW/FT4/Q65 タブ — SDR再接続でaudio_readyが二度と届かなくなるバグと修正（2026-07-22、GitHub Issue #12 派生）

#### 背景

Issue #12でSDR切断バグ（本ファイル「SDR専用のLock機能」節の直前、`_apply_transponder_state_to_rig()`
のRig1強制切断バグ）を修正しv0.2.29をリリースした後、報告者からCW Decoderタブで
「Input: SDR選択時、Levelメーターが常に『— dB』のまま」「Soundcardに切り替えると-98dBは
表示されるがデコードされない」という新しい報告があった。

#### 原因

`CwTab._connect_sdr_audio()`（`src/ui/cw_tab.py`）は「Start」ボタンを押した瞬間に一度だけ
`sdr_ctrl._pipeline`を取得し`pipeline.audio_ready`を購読するだけで、以降その参照を見直す
仕組みが無かった。一方`MainWindow._on_rig_slot_connected()`はRig 1/2が（再）接続される
たびに**新しい`SDRPipeline`インスタンスを毎回生成**する（`SdrControlWidget`自身は
`set_pipeline()`経由で正しく追従する）。`SdrRigAdapter.disconnect()`は切断時に
`pipeline.stop()`で実際にスレッドを止めるため、**CW Decoderの「Start」を押した後に
SDRが一度でも再接続されると、それ以降`audio_ready`は永久に届かなくなる**——Levelメーター
が「— dB」のまま固まっていたのはこれが原因だった。同一パターン（`__init__`時に一度だけ
`pipeline.audio_ready`を購読し、以降見直さない）がFT4タブ・Q65タブにも存在していた。

面白いことに`CwTab`には`notify_sdr_connected()`/`notify_sdr_disconnected()`という
そのためと思われるメソッドが既に定義済みだったが、`grep`した限りMainWindow側から
一度も呼ばれておらず、完全な死んだコードだった（誰かが対策しようとして配線を忘れたと見られる）。

**SSTV・Telemetryタブは調査の結果、同じ問題を抱えていないと判明した**。両タブは
`RadioControlWidget`の`rig_connected`/`rig2_connected`/`rig_disconnected`/
`rig2_disconnected`シグナルに直接接続しており（`_on_rig_connected()`/
`_on_rig_disconnected()`）、SDR再接続のたびに`getattr(rig, "_pipeline", None)`で
**都度最新のpipelineを取得し直して**再購読している（SSTVの`_connect_audio_source()`は
`_find_sdr_pipeline()`を毎回呼ぶ設計）。Telemetryタブに至っては、SDRが切断された時点で
`_on_rig_disconnected()`が受信自体を完全に停止する（`_on_stop()`）ため、再接続後は
ユーザーが改めてStartを押す必要はあるが、「見た目は動いているのに実は無音」という
ミスリーディングな状態には陥らない。FT4・Q65にも`rig_connected`/`rig_disconnected`への
接続自体は存在するが、これはRig 1（CAT、PTT用）の接続状態表示専用で、SDRパイプラインとは
無関係だった。

#### 修正

- `CwTab.refresh_sdr_pipeline(pipeline)`（`notify_sdr_connected`/`notify_sdr_disconnected`を
  置き換え）: 既存購読を解除し、`pipeline is None`（SDR切断）なら`Listening...`のまま
  停止し「SDR disconnected」を表示、実行中かつSDR入力選択中なら新しいpipelineへ再購読する
- `Ft4Tab.refresh_sdr_pipeline(pipeline)` / `Q65Tab.refresh_sdr_pipeline(pipeline)`:
  どちらも`_disconnect_sdr_audio(); _connect_sdr_audio()`を呼ぶだけ（`_connect_sdr_audio()`が
  `sdr_ctrl._pipeline`から常に最新値を取得し直す設計のため、これだけで十分）。入力ソースが
  SDR以外でも安全に呼べる（`_on_sdr_audio_chunk`/`_on_audio_chunk`側で入力ソースを判定して
  いるため、無関係な購読が残っても実害はない）
- `MainWindow._notify_comms_tabs_sdr_pipeline(pipeline)`（新設）: `_on_rig_slot_connected()`
  （新pipeline生成直後）・`_on_rig_slot_disconnected()`（`set_pipeline(None)`直後）の両方から
  呼び出す。`self._comms_tab_keys`（開いているCommunicationsタブの辞書）を走査し、
  `refresh_sdr_pipeline`を持つタブ（CW/FT4/Q65のみ、duck typing）にだけ通知する。
  **SSTV/Telemetryは意図的に対象外**——両タブは既に自前の`rig_connected`/`rig_disconnected`
  経由で正しく再購読しているため、ここから追加で呼ぶと同じpipelineに二重購読
  （＝音声チャンクが二重処理される）してしまう

#### 教訓

「SDRを再接続するたびに新しい`SDRPipeline`インスタンスが生成される」という設計は
`SdrControlWidget`自身は正しく追従するが、**それ以外の場所で`_pipeline`を一度だけ
キャプチャして使い回す実装は全て同じ罠を踏む**。新しくSDR音声を消費するタブ/モジュールを
書く際は、単に接続時に一度取得するのではなく、`refresh_sdr_pipeline()`のような明示的な
再購読フックを最初から用意するか、SSTV/Telemetryのように`rig_connected`/`rig_disconnected`
シグナルから都度取得し直す設計のどちらかを踏襲すること。またこの手のバグは「動いている
ように見えるが実は無音」という形で発覚しにくいため、レベルメーター等の診断表示があっても
「表示が動いていない＝データが来ていない」に気づくまで時間がかかることがある。

#### フォローアップ — v0.2.30でも再現、真因は別にあった（`request_audio`/`release_audio`、2026-07-23）

上記の再接続修正（v0.2.30）を投入した後も、報告者から「CW Decoderは相変わらず動かない。ただし
スペクトラムの中心周波数マーカーは効いていた」との再報告があった。スクリーンショットでは
SDR Control側のスペクトラムに強いCW信号がマーカー位置ぴったりに見えているのに、CW Decoder
タブ側は`Level: — dB`のまま——再接続は絡んでいない単発の新規セッションでの再現だったため、
上記の再購読バグとは別の、より根本的な原因があると判明した。

**真因**: `SDRPipeline.run()`（`src/sdr/pipeline.py`）は`if self._audio_enabled:`の中で
復調（`self._demodulator.process(iq)`）・`audio_ready`シグナルの発行・スピーカー再生
（`_play_audio()`）の3つ全てをまとめて実行しており、`_audio_enabled`を`True`にする
`set_audio_enabled()`は**`SdrControlWidget`自身の「Unmute」ボタン（旧 ▶ Start Audio）からしか
呼ばれていなかった**。CW Decoder・FT4・Q65・SSTV（アナログSSTVパスのみ。SSDVは
`AprsEngine`経由の別系統`pipeline.subscribe()`＝生IQ購読であり、この`_audio_enabled`
ゲートと無関係なため対象外。Telemetryタブも同様にAFSK/gr-satellitesとも`subscribe()`系統
のため対象外）は、どれも`pipeline.audio_ready`を購読するだけで、**自分から復調を有効化する
呼び出しを一切行っていなかった**。つまり「CW Decoderの'Start'を押す」だけでは何も起きず、
ユーザーが**別のSDR Controlタブに切り替えて『Unmute』も押す**という、UI上まったく
自明でない前提条件を満たさない限り、これらのタブは永遠に無音のままだった。

**修正**: `SDRPipeline`に参照カウント式の`request_audio(owner)`/`release_audio(owner)`
（`AudioDeviceManager`/`AprsEngine`と同じownerタグ方式）を新設。`run()`のゲート条件を
`if self._audio_enabled or self._demod_requesters:`に変更し、復調と`audio_ready`発行は
「SDR Control自身の再生ON、またはrequest中のタブが1つでもある」場合に実行するよう分離。
**スピーカー再生（`_play_audio()`）だけは`self._audio_enabled`のみに限定**——CW Decoder等が
`request_audio()`しただけでユーザーが望んでいないスピーカー出力まで勝手に始まることを防ぐ。
CW/FT4/Q65/SSTV（アナログ）のSDR購読開始・終了処理（`_connect_sdr_audio()`/
`_disconnect_sdr_audio()`または`_connect_audio_source()`/`_disconnect_audio_source()`）に
それぞれ`request_audio()`/`release_audio()`の対を追加した。

**教訓**: 「同じシグナル/フラグに複数の異なる目的（ユーザー向けスピーカー再生 vs.
デコーダーが必要とする復調済みデータ）を1本にまとめて載せる」設計は、片方の目的（この場合
SDR Controlの手動再生ボタン）を経由しない限りもう片方（デコーダー purposes）が機能しない、
という気づきにくい依存関係を生む。「別タブの無関係に見えるボタンを押さないと動かない」系の
不具合は、まず「このデータの発行が本当に自分の操作だけで有効化されているか、他の何かに
暗黙に相乗りしていないか」を疑うこと。今回も直前の再接続バグ修正（見た目は近い症状）を
先に見つけて満足しかけたが、実機での再検証（別セッション・再接続なしでも再現）がなければ
この2つ目の、より根本的な原因を見逃すところだった。

#### 2度目のフォローアップ — v0.2.31でも改善なし、真因は`_sdr_control`参照が最初から存在しなかったこと（2026-07-23）

`request_audio`/`release_audio`修正（v0.2.31）をリリースした後も、報告者から
「Level: --dB のまま、デコードも一切なし。変化なし」との報告があった。ここまで2回連続で
「見つけた原因を直しても症状が変わらない」という状況になったため、今度は`_connect_sdr_audio()`
の**入口**から丁寧に追い直した。

**真因**: `CwTab`/`Ft4Tab`/`Q65Tab`/`Ax100DigiTab`はいずれも
`getattr(self._radio_control, "_sdr_control", None)`でSDRパイプラインの入手元
（`SdrControlWidget`インスタンス）を探していた。しかし`RadioControlWidget`
（`src/ui/radio_control_widget.py`）は**`_sdr_control`という属性を一度も定義・設定して
いなかった**（`grep`で確認——クラス定義内に一切出現しない）。`MainWindow`は
`self._sdr_control = SdrControlWidget()`を**自分自身の**属性として保持するだけで、
`self._radio_control`（`RadioControlWidget`インスタンス）側にこれを渡す配線が
存在しなかった。そのため`getattr(...)`は常に`None`を返し、`_connect_sdr_audio()`は
`if sdr_ctrl is None: return`で毎回即座に抜けていた——**`pipeline.audio_ready.connect()`
にも今回追加した`request_audio()`にも一度も到達していなかった**。

これは今回の2回の修正（SDRPipeline参照の陳腐化対策・`_audio_enabled`分離）が
**両方とも無意味だったわけではなく**、どちらも実在する正しいバグ修正だったが、
その手前でそもそも`sdr_ctrl`自体を入手できていなかったため、一度も効果を発揮する
機会がなかった、という状況だった。CW Decoder（および実機未検証だがFT4・Q65・
AX100 Digiタブ）のSDR入力は、**実装されて以来一度も実際に動作したことがなかった**
可能性が高い（Soundcard入力側は別経路のため無関係。SSTV/Telemetry/SSDVは
`_find_sdr_pipeline()`で`self._radio_control._rig1`/`_rig2`を直接見に行く設計のため、
この`_sdr_control`属性欠落バグとは無関係で影響を受けていなかった）。

**修正**: `RadioControlWidget`に`self._sdr_control: Any = None`属性と
`set_sdr_control(sdr_control: Any) -> None`セッターを新設。`MainWindow`が
`self._sdr_control = SdrControlWidget()`を構築した直後に
`self._radio_control.set_sdr_control(self._sdr_control)`を呼んで配線する。
これにより`CwTab`/`Ft4Tab`/`Q65Tab`/`Ax100DigiTab`側の`getattr(...)`呼び出しは
一切変更せずに（元々あった参照経路がついに実体を持つようになるだけで）修正が完了する。

**なぜMeteorTabだけは無事だったか**: `MeteorTab`は`_on_open_meteor()`
（`main_window.py`）で`sdr_widget=self._sdr_control`という**明示的なコンストラクタ引数**
として直接渡されており、`getattr(radio_control, "_sdr_control", ...)`という間接参照に
依存していなかった。この設計の違いが、同じ「SDRコントロールタブの参照を他タブに渡す」
という目的に対して、なぜ一方は動き一方は完全に死んでいたかを分けた分岐点だった。

**教訓**: `getattr(obj, "attr_name", None)`によるダックタイピング的な参照取得は、
「そのobjが本当にattr_nameを持っているか」を型チェッカーが検証してくれない
（`Any`型を経由するため`mypy --strict`でも検出不能）。実際には一度も存在しなかった
属性への参照が、例外を投げず静かに`None`にフォールバックし続け、何年もの間気づかれずに
残っていた。新しくタブ間でウィジェット参照を受け渡す設計をする際は、`MeteorTab`のように
**コンストラクタの明示的な引数として渡す**か、今回のように**専用のセッターメソッドを
用意して呼び出し漏れが型として分かる形にする**方が、`getattr`によるダックタイピングより
事故を防ぎやすい。また、「原因を修正したのに症状が変わらない」が2回連続で起きたときは、
その原因が本当に実行パス上にあるのか（今回のように、もっと手前で早期returnしていて
一度もそこまで到達していない可能性）を疑い、修正箇所から遡ってエントリーポイントまで
実際に辿り直すこと。

#### CW Decoder — SDR入力を専用CW復調器化＋サンプルレート修正（2026-09-20）

**発端**: ARICA-2（436.830 MHz、CW）のIQ録音を再生パイプライン経由でCW Decoderに入れても
一切デコードされない、という報告。ウォーターフォールにはCWの点々線がはっきり見えていた。
録音自体はオフラインでも実タブ相当でも `2FFE8594EB880124` まで読める良好な信号だった
（キャリアは基準周波数より −927 Hz、S/N約21 dB。OrigamiSat-2は −221 Hz で弱い）。

**原因は2つ**（どちらも `src/ui/cw_tab.py` の SDR 入力）:

1. **サンプルレートの取り違え**: `_connect_sdr_audio()` が `self._rx_sample_rate = SAMPLE_RATE`
   （3200＝DeepCWモデルのレート）としていたが、SDRパイプラインの `audio_ready` は
   `AUDIO_RATE`＝48000 Hz。デコーダは48 kHzの音声を3.2 kHzとして扱い（音高・符号速度が
   約1/15）、20秒バッファも実質1.3秒分しか保持できなかった。最初の実装（2026-06-30）から
   存在した。同じ音声を 3200 と誤ってラベルすると全ウィンドウが空、48000 と正しく渡すと
   フレームが読める、で確認済み。
2. **SDR Controlの復調モードへの依存**: 音声を `pipeline.audio_ready` から受けていたため、
   SDR Controlのモードコンボ（既定 **USB**）がそのままCWデコーダに影響した。USBは
   同調周波数より下側のキャリアを除去するので、−927 Hz にいるARICA-2は音にならず、
   別の干渉波（2430 Hz付近）だけがデコーダに届いて文字化けした。CW/LSBなら届く。

**修正**: `src/comms/cw/sdr_demod.py` に `CwSdrDemod`（QThread）を新設。CWタブはSDR入力時、
`pipeline.subscribe()` でドップラー補正・Offset適用後の生IQを受け取り、**自前の
`Demodulator`（CWモード固定・AGC/ゲインは既定）**で復調する（`AfskAudioSdrDemod` /
`G3ruhSdrDemod` と同型）。出力は `SDR_AUDIO_RATE`（48000）で、タブはそれをレートとして
デコーダに渡す。`request_audio()` / `audio_ready` は使わない（デコーダのためだけに
パイプライン側の復調を回さずに済む）。効果:

- SDR Controlのモード・音量・AGC設定はCWデコーダに影響しない（スピーカー経路も無干渉）
- 実タブ＋再生パイプラインで、パイプラインのモードが **USB / NFM のままでも** ARICA-2 の
  フレームを読めることを確認済み

**Offset（Passband Tune）は依然として必要**: CW復調は実部をそのまま音にするので、キャリアが
DeepCWの入力範囲（400〜1200 Hz）とCW BPF（300〜3000 Hz）に入る位置にいなければならない。
`SDRPipeline` はIQを `exp(-j·phase)` で **Offset の分だけ下げる**ので、キャリアが
基準周波数から d Hz ずれている衛星は、Offset に `d − 700` 程度を入れると約700 Hzのトーンに
なる（OrigamiSat-2は d = −221 Hz → Offset ≈ −921 Hz。ARICA-2は Offset 0 で約935 Hz の
トーンになり、そのまま読める）。Offsetを合わせないとOrigamiSat-2は221 Hz付近に落ちて読めない。

**テスト**: `tests/test_cw_sdr_demod.py`（scipy必須のため `importorskip`。出力が48 kHz PCM
であること、キャリアが0 Hzの上下どちらでも約927 Hzのトーンになること）、
`tests/test_cw_tab.py`（`CwSdrDemod` をフェイクに差し替えるのでscipy不要。生IQの購読・
`request_audio` を使わないこと・レート48000・20秒バッファが実時間20秒分であること・
切断/再接続でのクリーンアップ）。

**教訓**: 「復調済み音声を別タブが横取りする」設計は、そのタブの設定（復調モード）が
デコーダの入力を黙って変えてしまう。データモードのデコーダは、`pipeline.subscribe()` で
生IQを受けて自前で復調する方が堅牢（Telemetry/APRSのAFSK・G3RUHは元々そうしている）。
また、サンプルレートを表す定数（`SAMPLE_RATE`）を「デコーダのモデルレート」と「入力音声の
実レート」の両方の意味で使い回すと、片方が変わったときに静かに壊れる。

**Q65 タブにも同じ種類のバグがあり同日修正（2026-09-20）**: `Q65Tab` は `pipeline.audio_ready`
（**48 kHz**・SDR Controlのモード依存）をそのまま受け取り、デコード直前に
`period * SAMPLE_RATE`（**12000**）でサンプル数を切り出していた。リサンプルも周波数の
調整も無く、48 kHz の音声を 12 kHz とみなしていた（FT4 は 2026-09-19 に修正済みで、Q65 だけ
取り残されていた）。FT4 と同じく `SdrUsbAudioTap`（[src/sdr/usb_audio.py](../src/sdr/usb_audio.py)、
生IQ購読→周波数どおりの12 kHz USB音声）に切り替えた。タップのワーカースレッドから
`_on_audio_chunk()`（`QComboBox` を読む）を直接呼ばないよう、`_sdr_audio_signal` シグナルで
GUIスレッドへ渡す。`request_audio()` / `audio_ready` は使わない。テストは
`tests/test_q65_sdr_source.py`（配線はフェイクタップでscipy不要、実際の12 kHz化のみ
`importorskip`）。**実機・実信号での検証は未実施**（Q65は知人の要望で搭載しており、
アンテナ等の受信環境が無いため）。

**CW Decoder タブの新API（2026-09-21）**: Telemetry タブの「CW TLM」モード用に、`CwTab` は
`frame_block_ready(text, start_utc, end_utc)`（確定文字を3秒を超える無音で区切ったブロック、
`comms/cw/block_extractor.py`）と `start_decoding()` / `stop_decoding()` / `is_decoding` を持つ。
時刻はライブなら現在の UTC、IQ 再生なら録音の開始時刻＋再生位置。詳細は
[docs/telemetry.md](telemetry.md)「CW TLM モード」。

#### SDRPipeline motorboating — 調査用の一時的診断ログ（`src/sdr/diag_log.py`・2026-07-25 追加）

上記一連の修正でCW Decoder等のSDR音声受信が実際に動くようになった後、報告者から新たに
「Telemetryタブ（SDR経由のAX.25受信）でStartを押すと、SDR Controlの音声再生がモーターボート
のようにブツブツ途切れる」「ISSやCWビーコンの音質も悪い」という報告があった。

コードを読んだ限りでは、TelemetryのSDR購読経路（`AfskDemodulator`/`G3ruhSdrDemod`、どちらも
`pipeline.subscribe()`経由）は`push_samples()`自体が`queue.put_nowait()`だけの軽い処理で、
重いDSP処理は自前の別`QThread`（`run()`）に逃がす設計に最初からなっており、
`SDRPipeline.run()`のループ自体を直接ブロックする作りにはなっていなかった。そのため
「購読者のコールバックがパイプラインスレッドをブロックしている」という当初の仮説は
コード上は否定的だったが、確定的な原因は特定できなかった（実機でのタイミング測定なしに
静的なコードリーディングだけでは判断できない領域）。

**方針**: 憶測で修正を入れる前に、まず`SDRPipeline`のループが実時間に追いついているかを
直接観測できる**一時的な診断ログ**を追加し、報告者に再現してもらってログを提出してもらう
方式にした（過去のFT4タイミング調査 `ft4_decode.log` と同じアプローチ）。

- `src/sdr/diag_log.py`: `get_sdr_diag_logger()` — `fbsat59.log`と同じディレクトリに
  `sdr_pipeline_diag.log`として出力。`logger.propagate = False`で共有ログには流れない
- `SDRPipeline.run()`: 1秒ごとに集計サマリーを1行出力
  （`iters`＝そのウィンドウでのループ回数・`partial`＝`read_samples()`が`_BLOCK_SIZE`未満の
  部分ブロックを返した回数・`avg_lag`/`max_lag`＝各イテレーションの所要時間から、処理した
  サンプル数に相当する実時間分を差し引いた値（正＝実時間に追いついていない）・
  `max_audio_write`＝`_play_audio()`の`write()`呼び出しにかかった最大時間・
  `audio_enabled`/`demod_requesters`＝そのときの状態）。毎ブロックではなく1秒集計にしたのは、
  ブロック長（`_BLOCK_SIZE=16384`）とサンプルレート次第では毎秒15〜140回のログになり
  膨大になるため
- `SDRPipeline._play_audio()`: `sounddevice.OutputStream`の`blocksize`は**最初の呼び出し時の
  PCM長に固定**されている（既存コード）。もし後続の呼び出しで異なる長さのPCMが渡されたら
  `blocksize_mismatch`として即座にログする——「部分読み取り時にPCM長が変わり、固定
  blocksizeのストリームに書き込むと不安定になるのでは」という仮説を直接検証するため
- `AfskDemodulator.push_samples()` / `G3ruhSdrDemod.push_samples()`: キュー満杯による
  サンプル取りこぼし（`contextlib.suppress(queue.Full)`で従来サイレントに握りつぶしていた）
  を、初回発生時と以降50回ごとにログするよう変更

**配布**: `scripts/collect_sdr_diag_log.bat`（Windows）— `collect_windows_sdr_log.bat`と
同じ「ダブルクリックでデスクトップにコピーするだけ」のパターン。GitHub上のraw URL経由で
リンクを渡し、報告者にダウンロード・実行してもらう。

**この診断ログは原因特定後に削除すること。** 過去の`TEMP_DOPPLER_RATE_LOG`と同様、
削除を忘れがちな一時的計測なので、次にこの節を読む際は調査が完了しているか確認し、
完了していればコード（`diag_log.py`本体・各所の呼び出し・このCLAUDE.md節）を削除すること。

### ログソフト連携 — UDP ADIF ブロードキャスト設計（src/comms/log_broadcast.py・2026-07-05 実装済み）

#### 概要

FT4・Q65・APRSでQSOがログされるたびに、ADIFレコード1件をUDPでブロードキャストするオプション機能。
wavelog-gate・JT-LinkerのようにUDPポートでプレーンなADIFテキストを待ち受ける軽量なログ中継ソフトとの
連携を想定している。**WSJT-Xが使うバイナリUDPプロトコル（JTAlert/GridTracker等が対象）ではない。**

#### 対象・対象外

| モジュール | 対象 | 除外されるもの |
|---|---|---|
| FT4 | 全QSO（LOGGED確定時） | — |
| Q65 | 全QSO（LOGGED確定・手動ログ両方） | — |
| APRS | `_is_confirmed_reply()` で双方向メッセージ交換が確定したものだけ | 位置ビーコン・ACKのみのやり取り・一方的な受信ログ |

Telemetry・SSTV/SSDV・CW Decoder・METEORは受信専用でQSOの概念がないため対象外。

#### APRSのADIF記録方針（2026-07-05 確定）

APRSには信号レポート交換という概念自体が無いため、確定したメッセージ交換は
`RST_SENT`/`RST_RCVD` とも固定値 `599`（フルクイエティング）としてログする。

またADIF 3.x仕様の `MODE` 列挙値に `APRS` は存在しない（正規の値は `PKT`）。
`MODE=APRS` のまま出力するとeQSL/LoTWがレコードを受け付けないため、APRSのQSOは
必ず `MODE=PKT` でログする（手動ADIFエクスポート・UDPブロードキャストの両方に適用）。
FT4/Q65は元々ADIF仕様の正規列挙値（`FT4`/`Q65`）なので対象外。

#### ADIFレコード生成の共通化（`src/ui/adif_utils.py`）

`build_adif_record(fields: dict[str, str]) -> str` が tag→value の辞書から
1レコード分のADIF文字列（`<EOR>` 込み）を生成する。空値のフィールドは自動的に省略される。
以下の両方から共有して使用することで、「エクスポートで見えるADIFフォーマット」と
「UDPで飛ぶADIFフォーマット」が将来ズレないようにしている:
- 手動一括エクスポート（`src/ui/log_export_dialog.py` の `LogExportDialog._collect_records()`）
- 今回のリアルタイムUDPブロードキャスト

#### フック位置

| モジュール | 関数 |
|---|---|
| FT4 | `Ft4QsoManager.log_qso()` → `_broadcast_adif()`（src/comms/ft4/qso.py） |
| Q65 | `Q65QsoManager._log_qso()` → `_broadcast_adif()`（src/comms/q65/qso.py） |
| APRS | `AprsTab.append_packet()` の `log=True` 分岐 → `_broadcast_adif()`（src/ui/aprs_tab.py） |

いずれもDBへのINSERT・commitが成功した直後にのみブロードキャストする（ログ失敗時は送信しない）。

#### `LogBroadcaster`（src/comms/log_broadcast.py）

- プロセス内シングルトン（`get_log_broadcaster()`）。`send_adif_record(adif_text: str)` は
  無効時は即return、有効時はUDPで送信（送信失敗は例外を握りつぶすのみ。fire-and-forgetの
  UDPが送信失敗でQSOログ処理自体を止めることは絶対に避ける）
- 各フック呼び出し時に毎回 `reload_settings(conn)` を呼んでから送信するため、Settings
  ダイアログ側から明示的にリロードを伝播させる仕組みは不要（次回QSO時に自動で最新設定を反映）
- 設定は `app_settings` テーブルに単一JSONキー `log_broadcast_settings` として永続化
  （`{"enabled": bool, "host": str, "port": int}`、デフォルト `127.0.0.1:2333`）。
  `core/notifier.py` の `notification_settings` と同じ「単一キーJSON blob」パターンを踏襲

#### Settings UI

`File → General Settings` に「Logging」タブを追加（`src/ui/settings_dialog.py`）。
Host はLAN内の別マシンも指定可能なフリーテキスト（デフォルト `127.0.0.1`）、Port は
1–65535のスピンボックス（デフォルト `2333`）。

#### テスト

`tests/test_log_broadcast.py` — 実UDPソケット（127.0.0.1・OS割当ポート）を使い、
有効/無効時の送受信・設定の永続化（不正なJSONからのフォールバック含む）・
シングルトン性を検証（ネットワーク・実ログソフト不要）。実機のwavelog-gate/JT-Linkerとの
疎通確認は未実施。

### AX100 Digi 機能設計（`src/comms/ax100digi/` + `src/ui/ax100_digi_tab.py`・2026-07 実装）

> MARMOTSat の衛星同定（NORAD 69912/98272）・CSP ヘッダー未確定問題の調査履歴と
> 有効化時の確定手順・HF DVB-S2 の保留状況・監視先は [docs/marmotsat.md](marmotsat.md)
> に集約。この節はプロトコルスタックと復調の実装詳細に限る。

#### 概要

MARMOTSat の VHF デジピータ（145.875 MHz）は、GreenCube（IO-117・435.310 MHz）と**同一の
AX100 "ASM+Golay" GMSK プロトコルスタック**を使う（MARMOTSat自身のドキュメントに
"equipment requirements ... are the same as for Greencube" と明記）。GreenCube用の
既存デコーダー資産（gr-satellites）は存在するが本アプリには組み込まれていなかったため、
ゼロから自前実装した。**実際の衛星IQキャプチャによる検証はまだ行っておらず**、現状は
自己符号化→自己復号のラウンドトリップテストで各プロトコル層の結線を検証した段階
（Phase 0/1）。実運用は Rig+サウンドカード（SSBモード）・SDR 両対応。

#### プロトコルスタック（gr-satellites のソースからビット精度で移植）

```
[32bit ASM同期語] [24bit Golay(24,12)長さフィールド] [frame_len バイト]
                                                          └─ CCSDS descramble（任意）
                                                             └─ RS(255,223) shortened（任意）
                                                                └─ CSPパケット（payload）
```

| モジュール | 内容 | 移植元 |
|---|---|---|
| `golay.py` | Golay(24,12) 拡張符号 encode/decode（シンドローム法、最大3ビット誤り訂正） | gr-satellites `golay24.c` |
| `randomizer.py` | CCSDS 擬似ランダム化（バイト単位 XOR シーケンス、8bit多項式LFSR） | gr-satellites `randomizer.c` |
| `rs_ccsds.py` | RS(255,223) CCSDS dual-basis のラッパー | PyPI `reed-solomon-ccsds`（純Python+numpy、ネイティブビルド不要） |
| `csp.py` | CSP (Cubesat Space Protocol) v1 ヘッダー（32bit：priority/source/destination/dest_port/source_port/flags） | CSPプロトコル仕様 |
| `frame.py` | 上記を結線するフレームコーデック本体（`find_frames()`/`encode_frame()`） | gr-satellites `u482c_decode_impl.cc` |
| `message.py` | GreenCube Digipeater Manual のアプリ層メッセージ形式 `$Src > $Dst, $SatName, STORE=$Time $Message` | GreenCube Digipeater Manual (Sapienza/S5Lab, Issue 1.1) |
| `gmsk_demod.py` | GMSK復調（非コヒーレント位相差判別器＋固定位相総当たりでのビットスライス） | 自前設計（後述） |
| `audio_bridge.py` | 実音声⇔複素ベースバンド変換（Hilbert FIR＋位相連続周波数シフタ） | 自前設計（後述） |
| `tx.py` | メッセージ→CSP→フレーム→GMSK音声波形の送信エンコーダー | — |
| `engine.py` | `Ax100DigiReceiver`（ローリングバッファ＋`push_samples()`/`decode_pending()`） | — |

**`reed-solomon-ccsds` を意図的に `dev` extras に含めていない**（`pyproject.toml` の
`ax100digi`/`packaging` extras のみに追加）。理由: Hamlib/ft8lib/libq65/libft4wsjt が
背負ってきたネイティブライブラリのクロスプラットフォームビルドの負担を避けるため、
純Python実装のパッケージをあえて選定した経緯があるが、それでも CI の
`pip install -e ".[dev]"` には含めていない（配布バンドルには `packaging` extras 経由で
同梱される）。この結果、`tests/test_ax100digi_*.py` は全て
`pytestmark = pytest.mark.skipif(not rs_ccsds.is_available(), ...)` で**CI上は常にSKIP**
される（これは意図した設計であり不具合ではない。詳細は「CIエラー調査で判明したこと」
参照）。

#### GMSK復調方式 — 固定位相総当たり方式（PLLなし、2026-07 確定）

AX100フレームは短い（最大258バイト、1200baudで約1.7秒）ため、SDRのクロックドリフトが
無視できるという前提のもと、継続的なPLL/クロックリカバリループではなく、**8候補位相の
総当たり**（「フレームデコーダー自体がその位相の良し悪しの判定基準になる」方式）を採用。
非コヒーレント位相差判別器で復調した後、8つの候補開始位相それぞれでビットスライスを
試み、`frame.find_frames()` に通して実際にフレームが取れた位相を採用する。継続的な
クロック追従が必要になるほど長時間の信号ではないため、この単純な方式で十分という判断。

#### Rig+サウンドカード（SSBモード）音声ブリッジ

GreenCube自身の運用方式（SSBパスバンド内に固定オーディオオフセットでGMSK信号を乗せる、
`DEFAULT_SHIFT_HZ = 1600.0`）を踏襲。`audio_bridge.py` の `AnalyticSignalConverter`
（Hilbert FIR変換器）で実音声を複素解析信号に変換し、`FrequencyShifter`（位相連続
ミキサー）で1600Hzオフセットを除去/付加することで、SDRの複素I/Qパスと共通の
`GmskDiscriminator`/フレームデコーダーを両入力方式で共用できる。

#### タブUI（`src/ui/ax100_digi_tab.py`）— 段階的なUX改善の経緯

以下は全てユーザーからの明示的な要望を受けて実装した機能（実装順）:

| 機能 | 内容 |
|---|---|
| Input/Output選択 | Rig Soundcard / SDR のラジオボタン切り替え |
| PTTシーケンス | `_TxWorker`（`ft4_tab.py`と同じ素の`threading.Thread`パターン）。lead 0.20s / tail 0.50s は GreenCube `config.ini` の `KeyUpDelay`/`KeyDownDelay` デフォルト値と一致させた |
| 自局コールサイン | メッセージ送信枠での入力欄を廃止し `_get_my_call()` が `app_settings['callsign']`（File > Set QTH で設定）を毎回読み直す方式に変更（キャッシュしない＝設定後の再起動不要） |
| To/Satellite/STORE= の1行化 | 3つの入力欄を1行にまとめてコンパクト化 |
| メッセージ本文の履歴 | `_remember_content()` — 最大20件・重複排除・先頭移動、コンボから選択可。専用の消去ボタンあり |
| CSPアドレス設定 | `_CspSettingsDialog`（Priority/Source/Destination/Dest Port/Source Portを編集可能）。`DEFAULT_CSP_HEADER = CspHeader(priority=1, source=1, destination=5, dest_port=10, source_port=20)` は**実際のMARMOTSat/GreenCube地上局に対して未確認のプレースホルダー**（GreenCube Digipeater Manualはアプリ層メッセージ形式は精密に文書化しているが、CSPアドレッシング自体は非公開）——このため設定を露出してユーザーが調整できるようにしてある |
| 手動スケルチ | `_squelch_slider`（範囲0-60、デフォルト0=OFF）。`_peak_dbfs()`（実音声・複素IQ両対応、`np.abs()`ベース）で毎チャンクのピークdBFSを計算し `_passes_squelch()` で足切り。「Export CSV」ボタンの左に配置（ユーザー指定の位置） |
| UTC/Local時刻表示 | `set_use_utc()`（duck-typed、`MainWindow._notify_comms_tabs_use_utc()`から呼ばれる） |
| CSV/ADIFエクスポート | CSV: 全行ダンプ。ADIF: `dest = my_call` の行のみ（＝自局宛の確認済み交信のみ。APRSの`_is_confirmed_reply()`と同じ考え方） |
| DB永続化 | `ax100_digi_log` テーブル（`_ensure_table()`）— 受信フレームは毎回`_persist_frame()`でINSERT |

#### ノイズ/無音を誤ってデコードしてしまう不具合と修正（2026-07）

**症状**: 無線機を接続していない（無音入力の）状態でも、何かのメッセージらしきものを
デコードしてしまう、というユーザー報告。

**原因**: Golay(24,12)は2^24の符号空間のうち有効な符号語は4096個しかないが、各符号語の
半径3の誤り訂正球が空間の大部分（約58%）を覆っている。このため**ランダムな24ビットの
Golayフィールドでも約58%の確率で「訂正成功」してしまい**、たまたま復号された `rs_flag`
ビットが0（RS未使用）だった場合、続く `frame_len` 分のランダムバイト列が**一切の追加検証
なしに**「ペイロード」として受理されてしまう。RS(255,223)はランダムデータに対して
天文学的に低い確率でしか成功しないため、これをフィルタとして使うのが最も効果的。

**修正1（`frame.py`）**: `find_frames()`/`_try_decode_at()` に `require_rs: bool = True`
（デフォルトTrue）を追加。Golay復号結果の `rs_flag` が False の候補は無条件で棄却する。
GreenCube/MARMOTSatの実運用スタックは常にRSを使うため、実フレームを誤って棄却することは
ない。統計的検証（`np.random.default_rng(seed)`, 20シード・各200万ビットのノイズ）で、
`require_rs=False` では19/20シードで疑似フレームが発生するのに対し、`require_rs=True`
では全シードで0件を確認（`tests/test_ax100digi_frame.py`）。

**修正2（手動スケルチ）**: 上記のRS必須化だけでは「強すぎるフィルタにすると逆に本物の
弱信号もデコードできなくなるのでは」というユーザー懸念があったため、静的なフィルタ強化
だけに頼らず、ユーザー自身が信号強度に応じて調整できる**手動スケルチスライダー**を追加
（上表参照）。要求なしにスケルチ自体を実装するのではなく、まずRS必須化を提案・実装した後、
「スケルチを強力にしすぎると信号がデコードできなくなるのでは」というユーザーの的確な
懸念に応える形でスライダー方式に落ち着いた。

#### Quick Comms Panel が常に29MHzのトランスポンダーを選んでしまうバグと根本原因（2026-07）

**症状**: `is_ax100_digi_transmitter()`（NORAD 98272 かつ description に "MODE V" または
"DIGIPEATER" を含む）のマッチャーを実装し `COMMS_TAB_CONFIG["ax100digi"]` に登録しても、
Quick Comms Panel の Input Source コンボは常に145.875MHzのデジピータではなく29MHz帯の
HF系トランスミッタ（MARMOTSatは同一NORAD IDに HF CW ビーコン・HF DVB-S2・HF LFM
Sounderなど複数のトランスミッタを持つ）を選んでしまい、マッチャーの文字列条件を
何度調整しても解消しなかった。

**根本原因**: `MainWindow._refresh_radio_control()` のSQL SELECT文が**そもそも
`norad_cat_id` 列を一切SELECTしていなかった**。このため各トランスポンダーdictには
`norad_cat_id` キー自体が存在せず、`xpdr.get("norad_cat_id")` は常に `None` を返し、
マッチャーは**すべての候補を無条件で拒否**していた。呼び出し元の
`next(..., 0)` はマッチが一つも無い場合デフォルトのインデックス0（＝周波数最小のエントリ
＝29.410MHz）に静かにフォールバックしていたため、「マッチャーが機能していない」ことが
画面上は「間違ったトランスポンダーが選ばれる」としか見えず、原因特定に複数ラウンドの
デバッグを要した。修正はSELECT句に `norad_cat_id`（後に `source` も）を追加するだけ
だったが、実際の挙動再現には `_refresh_radio_control()` を通した完全なDB経由の
エンドツーエンドテストが必要だった。

#### SATNOGSデータ不備への対応 — コミュニティトランスポンダーエントリ（2026-07）

MARMOTSatは打ち上げ直後で、SATNOGS側のこのVHFトランスミッタのデータが不完全（
`mode=AFSK`・アップリンクなしのまま登録されている）。`src/data/community_transmitters.json`
に `community-marmotsat-digi` エントリ（NORAD 98272、up=down=145.875MHz、`mode="USB-D"`
[LSB-DではなくUSBをユーザーが選択]、`type="Transceiver"`）を追加し、正しい周波数・モードを
提供する。SATNOGSの不正確なエントリと本エントリの両方が `is_ax100_digi_transmitter()`
にマッチしてしまうため、`mode_detection.pick_preferred_transponder_index()` を新設し、
**`source='community'` のマッチを常に優先**するようにした（単純な最初のマッチだと、
DBクエリのソート順次第でどちらが選ばれるか非決定的になってしまうため）。

**仮ID 98272 → 実ID 69912 への追随（2026-09-06）**: その後 MARMOTSat は実 NORAD ID
**69912** に移行し（仮ID→実ID移行パイプライン、[docs/tle.md](tle.md) 参照）、仮ID
98272 の `satellites` 行は `is_hidden=2` になった。SATNOGS は実ID 69912 側に
「Mode V/V Digipeater」（`mode="FSK AX.100 Mode 5"`）を登録済み。ところが
`is_ax100_digi_transmitter()` は `_MARMOTSAT_NORAD_ID = 98272` をハードコードしたまま
だったため、(1) 実ID 69912 のデジピータ行にマッチせず、(2) 98272 の community 行は
`get_norads_for_tab()` の `is_hidden=0` 結合で除外され、結果
`get_norads_for_tab(conn, "ax100digi")` が**空リストを返し AX100 Digi の Quick Panel
衛星フィルタに MARMOTSat が出てこなくなっていた**。対応:
- `mode_detection._MARMOTSAT_NORAD_IDS = frozenset({69912, 98272})` に変更し両IDを許容
  （98272 は community override が当面キーにしているため残す）
- `community_transmitters.json` の `community-marmotsat-digi` の `norad_cat_id` を
  98272 → 69912 に付け替え。`load_community_transmitters()` は uuid をキーに
  `norad_cat_id` を in-place UPDATE するため、次回起動で実ID側へ移動し、SATNOGS の
  69912 デジピータ行と共存する（`pick_preferred_transponder_index` が community を優先）

#### CIエラー調査で判明したこと（2026-07-24）

上記のコミュニティトランスポンダーエントリ追加（community衛星が3件→4件に増加）が原因で、
`tests/test_main_window.py` にハードコードされていた衛星数のアサーション3箇所
（`test_satellite_list_populates_from_db`・`test_empty_db_gives_empty_satellite_list`・
`test_all_norads_populated`、いずれも「2 from populated_db + 3 community satellites」等の
コメント付きで固定値を期待していた）が実数と1件ずれて全滅した。`gh run view <run-id>
--log-failed` でCIログの `FAILED` 行を辿って特定（`assert 7 == 6` 等の形で表示される）。
`community_transmitters.json` に新しい衛星を追加する際は、この種のハードコードされた
件数アサーションが他にないか確認すること（`grep -n "community satellite" tests/`）。

#### mypy とオプショナルインポートの落とし穴（`rs_ccsds.py`、通常パターンとの違い）

本ファイル既出の「mypy とオプショナルインポートの注意点」で示した
`try: from X import Y / except ImportError: Y = None` パターンは、CIの
`ignore_missing_imports=true` によりパッケージが**インストールされていない**環境でのみ
機能する。`reed-solomon-ccsds` はローカル開発環境に**実際にインストールした**ため、
このパターンのままだと mypy が実在する型を推論し `None` への再代入と衝突して
`Incompatible types in assignment` エラーになった。`rs_ccsds.py` では
`import reed_solomon_ccsds as _rs`（モジュール全体を1つの名前でインポート）とし、
`except ImportError: _rs = None` → 使用箇所で `if _rs is None: raise ...` という
narrowing を行う方式に変更して解決。**この関連コードを修正する際は、必ずローカル環境で
`pip uninstall reed-solomon-ccsds` / `pip install reed-solomon-ccsds` を切り替えながら
両方の状態でmypyを実行して確認すること**（CIは常に未インストール状態のため、ローカルで
インストール済み状態のみ確認すると見落とす）。

#### 未検証・今後の課題

- **実際の衛星IQキャプチャによる検証を一度も行っていない**（自己符号化→自己復号の
  ラウンドトリップテストのみ）。GMSK復調パラメータ（判別器の帯域幅等）・TXのCSP
  ヘッダーデフォルト値（`DEFAULT_CSP_HEADER`）は実運用で調整が必要になる可能性が高い
- 手動スケルチスライダーの適正なデフォルト値・実際の弱信号でのRS要求フィルタとの
  兼ね合いは実機・実パスでの検証待ち

---

### Message Box/Digipeater タブと ARICA-2 メッセージボックス（2026-10-01 実装）

**未実機検証**。フレーム形式は公式非公開で、JI1IZR 氏の公式 Windows ツール（.NET）を
逆アセンブルした [N6RFM/ARICA2-linux-groundstation](https://github.com/N6RFM/ARICA2-linux-groundstation)
の記述を元にしている（公式ツールはバイナリのみ公開、ソース・仕様書なし。JAMSAT の
ページから配布。運用 2026-09-29〜10-13、後フェーズで画像伝送の予定）。仕様が変わる／
公式仕様が出たら `src/comms/arica2/message_box.py` の定数を突き合わせること。

#### 構成

| 部品 | 内容 |
|---|---|
| メニュー Communications > Message Box/Digipeater | 旧「AX100 Digi」を改名（**表示名のみ**。内部キー `ax100digi`・DB `ax100_digi_log`・`ax100_digi_tab.py` はそのまま） |
| `ui/message_box_tab.py` `MessageBoxTab` | プロトコルコンボ（AX100 / ARICA-2）＋`QStackedWidget`。入力（音声/SDR）を切替時に片方へ寄せる。`set_use_utc`/`refresh_sdr_pipeline` を転送。設定 `message_box_tab_settings` |
| `ui/arica2_panel.py` `Arica2Panel` | 受信ログ・アップリンクウィンドウ表示・送信モード（手動/自動）・Upload/Confirm/Parrot/Download・設定 `arica2_settings`・DB `arica2_log` |
| `comms/arica2/message_box.py` | `build_command()`（19 バイトのペイロード）/`parse_downlink()` |
| `comms/arica2/window_detector.py` | `BeaconWindowDetector`（SDR の生 IQ から CW ビーコンの終了を検出） |
| `AprsEngine`（`comms/aprs/engine.py`） | `start_sdr_direwolf(..., tx=True)`（SDR 受信＋サウンドカード送信）・`send_raw()`・`can_transmit` を追加 |
| `mode_detection.is_message_box_transmitter` | AX100 マッチャー＋ARICA-2（NORAD 68796/98329 かつ GMSK/4800）。CW ビーコン送信機は除外 |

#### プロトコル（逆解析、未検証）

436.830 MHz、**4800 baud G3RUH GMSK**（アップ・ダウン同一周波数）。20 スロット、1 件 8 文字、
48 時間保存、**1 コールサイン 1 スロット**（衛星が割り当てる）。アップリンクが通るのは
**CW ビーコン直後の約 15 秒**。

アップリンクのペイロード（Direwolf の KISS に渡す 19 バイト。HDLC フラグ・FCS は Direwolf、
FEND・コマンドバイトは KISS が付ける。N6RFM の「22 バイトフレーム」＝ FEND＋`00`＋19＋FEND）:

```
42 F8 BD | 種別2バイト | コールサイン6(空白0x20埋め) | メッセージ8(NUL埋め)
種別: Download = 0x40+(slot//2), (slot%2)*128 ／ Upload = 50 00 ／ Confirm = 60 00 ／ Parrot = 70 00
```

ダウンリンク（Direwolf の KISS で届く形、FCS 除去済み）は**標準的な AX.25 UI フレーム**:
`宛先6(ASCII<<1)+SSID | 送信元6(ASCII<<1)+SSID | 03 | F0 | 平文 ASCII`。2026-10-02 の実パス
（16:03:49 JST）で傍受した `JS1YSD > JI1IZR : saved 'DL7NDR73' at box: 1`（公式ツール作者 JI1IZR 局の
Upload への応答）で確認した。N6RFM の「宛先 5 バイト」は 6 文字コールサインでは成り立たず（初版の
`parse_downlink()` はこれで `?` 表示になった）、`parse_downlink()` は標準形式を先に試し、5 バイト宛先形を
フォールバックにする。**他局宛の応答も傍受できる**（受信ログの「To」が他局になる）。

#### 公式ページとの照合（2026-10-05）

研究室の公式ページ（https://sakamotolab.phys.aoyama.ac.jp/research/current_space/ARICA-2/amateur 、英語版 `ARICA-2_en/amateur`）に
フレーム仕様が公開された。照合結果:

- 21 バイト固定 = `0x42` + 衛星独自フレーム 18 バイト + AX.25 FCS。ペイロード 19 バイト＋Direwolf の FCS と一致。
  ページの 16 進例 3 つの FCS（`9D 44`/`BE D5`/`8F C1`）は CRC-16/X.25 の計算値と全て一致（ページの列は信頼できる）。
- Download ID=5 = `42 F8 BD 42 80 ...` は本実装の式（`0x40+id//2`、`(id%2)*128`）と一致。
- **コールサインは 6 文字固定で、足りなければ空白 0x20 埋め**（旧実装は NUL 埋めだった。6 文字局には影響なし）。
  メッセージは 8 バイト固定の 0x00 埋め。**メッセージ途中の 0x00 以降は保存されない**。
- **Upload の種別バイト（解決済み、2026-10-05）**: ページの Upload の例は `42 F8 BD 40 00 ...` だが、同ページの説明
  （type: 0b00=Download, 0b01=Upload, 0b10=Confirm, 0b11=Parrot）では Upload=`50 00`。ページ下の**公式コマンド生成フォーム**
  （type=Save message、call sign=JS1YSE、message=AAA、Message ID=1）の出力は `42F8BD50 80 4A5331595345 ...` で、
  **種別バイトは `50`**（byte5 の `80` は Message ID=1 の最下位ビット。Upload では無視される）。本実装（Upload=`50 00`、
  Confirm=`60 00`、Parrot=`70 00`）が正しく、**ページの例 `40 00` は誤記**。画像モードの例 `40 80` も Mode ビットが説明と合わない。
  ビット配置（ページの表）: byte1=`42`、byte2=`F8`、byte3=`101111`+Mode 下位2bit、byte4=Mode 上位2bit+Type 2bit+Message ID 上位4bit、
  byte5=Message ID 最下位1bit+Packet ID 7bit、byte6–11=コールサイン、byte12–19=メッセージ、byte20–21=FCS。Mode=0b0101（メッセージ）/0b0110（画像）。
- ビーコンは **25 秒ごと**、**衛星は CW/GMSK 送信中はアップリンクを受け付けない**（「ビーコン後 15 秒」は公式の記述ではない）。
- 運用の制限: 運用期間 2026-09-29〜10-13。**青山学院の運用が 16:00〜19:00 UTC のパスを通常使うので、アマチュアは送信しない**
  （アプリは警告しない。ユーザー判断で不要とした）。
- 応答（ダウンリンク）の例は標準 AX.25: `C0 00 94 A6 62 B2 A6 8A 60 94 A6 62 B2 A6 88 E1 03 F0 "saved 'AAA' at box: 1"`、
  満杯時は `message_box is full now`。

#### 入出力と制約

- **送信はサウンドカード（Direwolf）経由のみ**。SDR は送信できない。
- 「SDR（送信は無線機）」: SDR が受信＋ビーコン検出、無線機が送信。`DirewolfManager.start()` /
  `AudioBridge` は元々 SDR 入力と出力デバイスの同時指定に対応しており、`AprsEngine` に
  `tx=True` を足しただけ（`_sdr_tx` フラグ。ボーレート再同期・既存受信専用セッションの再起動でも維持）。
- 「Rig Soundcard」: 受信も送信もサウンドカード。ビーコン検出なし → **手動のみ**（自動は無効化）。
- Direwolf は `AprsEngine` のプロセス共有シングルトン（**受信専用**）。Message Box は owner `"ARICA-2 Message Box"`。
  MODEM は 4800 固定（`MODEM 4800 G3RUH`、`ARATE 48000`）。APRS/Telemetry タブが別ボーレートで
  動いていると奪い合いになる（`sync_sdr_baud`/`restart_if_modem_changed` が 4800 へ再起動する）。
- 無線機側は 4800/9600 の FM データ端子（DATA/9600 ポート）が要る。SSB 経路では G3RUH は通らない。
- `send_raw()` の待ち時間は既定 `_TX_AUDIO_S=0.6` 秒（TXDELAY 300ms＋約 25 バイト＋TXTAIL）。

#### アップリンクウィンドウ検出（`window_detector.py`）

CW ビーコンは無変調キャリアのキーイングなので、**CW をデコードせず**「同調周波数付近（±3 kHz、
DC ±250 Hz 除外）の狭帯域スペクトル線が一定時間続いた後に消えた」ことで終了を検出する。
粗い箱型間引きで約 24 kHz にし、2048 点 FFT（約 85 ms）の**最大ビン／中央値**を見る。
GMSK ダウンリンクは数 kHz に広がるので線として立たない。

- 閾値 **14 dB**（既定）。純ノイズでも最大ビンは中央値の約 8 dB 上、10 dB 超えが約 8 フレームに 1 回
  あるため 10 dB だと終了判定が毎回リセットされる（初版の不具合。合成信号テストで発覚）。
- `gap_s=1.5` 秒無信号で終了、`min_burst_s=3.0` 秒未満の線は無視、`window_s=15.0`。
  イベントの `remaining_s` ＝ 15 秒 − gap（検出に要した無音時間）。**これらは全て仮の値で、
  ビーコンの実際の周期・窓の起点（各項目の後か、全体の後か）は未確認**。実機で要調整。
- 時刻は入力サンプル数で数える（壁時計に依存しない）。呼び出し側がイベント受信時刻から期限を作る。
- 検出器は SDR パイプラインの `subscribe()`（Doppler/Offset 補正後の生 IQ）で受け、イベントは
  Qt シグナルでメインスレッドへ渡す。

#### 「Message ID」欄（2026-10-01）

公式 JI1IZR ソフトの入力欄名に合わせ、Download 横のスロット欄を「Message ID」（1〜20）にした。
公式でも Upload/Confirm/Parrot では欄が出るが**生成される 16 進に影響しない**（衛星が 1 コールサイン
1 スロットを自動割当。Libre Space の投稿者の記述。公式の画面画像は未確認）。使うのは Download のみ。

#### 衛星・トランスミッターの自動選択（2026-10-01）

タブ内のプロトコルコンボを切り替える（および前回が ARICA-2 の状態でタブを開く）と、`MessageBoxTab.satellite_requested(tab_key, norad)`
→ `MainWindow._on_comms_satellite_requested()`（Comms Quick Panel の衛星コンボと同じ経路）で衛星（ARICA-2 = 68796、
AX100 = MARMOTSat 69912）とマッチするトランスミッターが Radio Control に入る。ARICA-2 の SATNOGS には
436.830 MHz の GMSK 4800 が**2つ**あり（`Mode U - GMSK4k8 - AX.25` = テレメトリ・UL なし、`Mode U/U - Message Exchange + Camera Downlink`
= UL あり）、`is_arica2_message_box_transmitter()` は説明に `MESSAGE` を含む後者だけに合わせる（先に前者が合うと
最初の一致が選ばれて誤る。初版の不具合）。

#### 送信は Direwolf では行わない — 自前の G3RUH 送信音声（2026-10-07）

**重大な発見**: 初版（2026-10-01〜）は ARICA-2 の送信を `AprsEngine`/Direwolf の KISS で行っていたが、
**Direwolf は送信音声を標準出力に書かない**。2026-10-02〜10-07 のパス（計 20 回超の送信）で応答が一度も無く、
10-07 15:25 のパスの録音を調べて判明した:

- Direwolf 1.6/1.7/1.8.1 のソース（`audio.c`/`audio_portaudio.c`）に **`stdout` という音声出力種別は無い**。音声入力は
  サウンドカード・`stdin`・UDP の 3 種類だけで、出力は常に実サウンドデバイス。`ADEVICE stdin stdout` では
  出力デバイスが開かれず（起動時に `audio_portaudio.c` の「出力バッファサイズ 0」警告が出る）、送信フレームを
  受けても `[0L] ...` と表示するだけで波形は捨てられる。
- 単体実験（アプリと同じ構成）: 1200・4800・9600 baud いずれも標準出力に流れるのは**文字のみで PCM は 0 バイト**。
- したがって従来は、アプリが DTR で PTT だけ入れ、**無変調のキャリアを約 0.8 秒送っていた**。受信音声の録音には、
  送信ごとに約 0.8 秒の無音（無線機が送信中に受信を止める）が出ていたので PTT 自体は入っていた。
  `AudioBridge` の送信ループ（Direwolf の標準出力→サウンドカード）は、実際には起動バナー等の**ログ文字を音声として再生**していた。
- **APRS タブの送信（`AprsEngine.send_message`/`send_position`）も同じ設計で、同様に動いていなかった** → 2026-10-07 に下記「APRS タブの送信」で修正。

**対処**: ARICA-2 パネルは Direwolf を**受信専用**にし（`start_rig(..., transmit=False)`、SDR は従来どおり受信専用）、
送信音声を `comms/aprs/g3ruh_tx.py` で自前生成して、`_Arica2TxWorker`（FT4/AX100 と同じ素のスレッド方式）が
サウンドカード出力へ再生しつつ `rig.set_ptt()`（DTR）で送信する。PTT は音声の 0.2 秒前に入れ、0.2 秒後に切る。

`g3ruh_tx.py` は Direwolf 1.8.1 の `hdlc_send.c`/`gen_tone.c` の移植（`MODEM 4800 G3RUH`/`9600`）:
フラグ（TXDELAY 300 ms 分）→ FCS（CRC-16/X.25、下位バイト先）付き・ビットスタッフィング・LSB 先頭 → NRZI（0 でトグル、
1 で保持）→ G3RUH スクランブラー（x¹⁷+x¹²+1）→ 波形（スクランブル後のビットが前のビットと違うときだけ、その 1 ビット時間で
半余弦のなだらかな遷移、同じなら一定。レベルは 0→+1、1→-1）→ フラグ（TXTAIL 100 ms 分）。
**検証**: ① 独立のデコーダー（ビット末尾でサンプル→デスクランブル→NRZI→アンスタッフ→FCS）で往復一致、
② **Direwolf 自身の 4800 G3RUH 受信（`stdin`）が、生成した音声から ARICA-2 のアップリンクフレームを読み戻した**
（`tests/test_g3ruh_tx.py`。Direwolf が無い環境ではスキップ）。**実機（衛星）での送信は未確認**。

`TX Level` スライダー（**dB 単位**、-60〜0 dB、既定 0 dB。FT4/Q65 と共通の `ui/tx_level.py`、`arica2_settings.tx_level_db`
に保存。初版はリニア %（`tx_level`）で作ったが、データ入力が敏感な無線機ではリニアでは下の数 % に押し込まれて
効かないため dB に変更。旧キー `tx_level` は dB へ移行）は、この自前音声の振幅（full scale = 0 dB）に掛かる。
FM では送信レベルが**偏移**を決める（SSB/USB-D の ALC 基準の目安 -25 dB 付近は当てはまらない）。
Mac の出力音量は固定し、アプリのスライダーと無線機の FM PKT TX GAIN（メニュー 078）で合わせる。
`AprsEngine` に残る Direwolf 送信用の部品（`send_raw`・`tx=True` の SDR 送信・`set_tx_gain`、`AudioBridge` の
ゲイン/ピークログ）は削除した。出力デバイスの排他: 他タブ（APRS の Direwolf など）が Sound Card 出力を握っていると
`Sound card output is in use by ...` で送信できない。

#### APRS タブの送信を自前の変調音声に変更（2026-10-07）

ARICA-2 と同じ原因（Direwolf は送信音声を標準出力に書かない）で、APRS タブの送信（メッセージ・位置ビーコン）も
**PTT だけ入って無変調だった**。`AprsEngine` は次のようにした:

- `send_message()`/`send_position()` は AX.25 フレーム（既存の `_build_aprs_message/_position`）を作り、
  `comms/aprs/ax25_tx.py::build_ax25_audio(frame, modem)` で**変調音声を自前生成**する。**1200 baud =
  Bell 202 AFSK**（`afsk_tx.py`: mark 1200 Hz / space 2200 Hz、連続位相、NRZI の 1=mark）、**4800/9600 baud =
  G3RUH**（`g3ruh_tx.py`）。HDLC/NRZI/FCS は共通（`hdlc_nrzi_bits`、Direwolf `hdlc_send.c` の移植）。
  modem は `engine.current_modem`（Auto/1200/4800/9600 の選択結果）。
- 音声の再生と PTT は共通ワーカー `comms/audio_tx.py::PttAudioTxWorker`（素のスレッド、PTT は 0.2 秒前に入れ 0.2 秒後に
  切る。サウンドカード出力は `AudioDeviceManager` の owner `"APRS"` で排他取得）。ARICA-2 パネルも同じワーカーを使う。
- **TX Level スライダー**（dB 単位、-60〜0 dB、既定 0 dB）を「Send Message」行に追加（`aprs_settings.tx_level_db` に保存、
  `engine.set_tx_level_db()`）。音声はフルスケールで生成されるため、FM の偏移に合わせて下げる。
- 送信できない理由（リグ未接続・サウンドカード出力未設定・送信中）は `error_occurred` で入力欄の下に出る。
  **送れなかったときは、メッセージ欄の文字を残し、受信ログに「送信済み」エコーも出さず、QSO の待機にも入れない**
  （以前は送れていなくても記録していた）。`send_message()`/`send_position()` は `bool` を返す。
- **Direwolf は全面的に受信専用**にした: `AprsEngine.start_rig()` の出力デバイス取得、`AudioBridge` の送信ループ
  （標準出力のログ文字を音声として再生していた）、`DirewolfManager` の `acquire_output` を削除。
  Telemetry/SSTV タブは元から受信のみ。
- **検証**: 独立の AFSK 受信機（ビットごとに mark/space のエネルギー比較→NRZI→HDLC→FCS）で往復一致、
  **Direwolf 自身の `MODEM 1200` 受信が、生成した音声から APRS フレームを読み戻した**（`tests/test_afsk_tx.py`）。
  **実機（衛星・無線機）での送信は未確認**。

#### 無線機の受信音声だけでビーコン終了を検出する自動送信（2026-10-09）

従来、ARICA-2 の「Auto（次のウィンドウで送信）」は SDR の I/Q でビーコン終了を検出するため、受信入力が
Sound Card（FT-991 の USB 音声）のときは選べなかった。2026-10-09 の実パスで手動送信 15 回のうち窓に入ったのは 6 回
だけだった（残りは衛星が CW を送信中。ARICA-2 は CW 中は受け付けない）ため、**音声だけの検出器**
`AudioBeaconWindowDetector`（`comms/arica2/window_detector.py`）を追加した。

- **原理**: CW ビーコンは FM の搬送波のキーイングで、FM 受信機の音声では **キーダウン（搬送波あり）= 弁別器ノイズが
  無信号時の 0.3〜0.4 倍に静かになる**（quieting）。50 ms ごとの RMS が、直近 30 秒の 70 パーセンタイル（ノイズ基準）の
  0.55 倍未満ならキーダウンとみなす（CW は周期の約半分なので、中央値ではなく高めのパーセンタイルを基準にする）。
- **パラメーターの根拠（2026-10-09 の録音）**: 周期 約 42 秒（CW 約 21 秒 + 空き約 21 秒）。**CW 中の単語間の無音が最長
  2.35 秒**あったので、終了判定の無音は 1.5 秒ではなく **3.0 秒**（窓の 15 秒のうち残り 12 秒で通知）。弱い信号で
  搬送波が出入りする短い区間は誤検出になるので、**10 秒以上続いた区間だけ**を CW とする（実際の CW は 19〜21 秒）。
- **自分の送信のマスク**: 送信中は受信機の音声が約 1 秒ミュートされ、キーダウンに見える。`Arica2Panel` が送信の
  開始〜終了（＋0.6 秒）を `set_transmitting()` で除外する。
- 録音のオフライン再生で確認: 今日の録音から CW 終了 3 件（15:05:40、15:08:49.9、15:09:31.0 の各 +3 秒）を検出、
  純ノイズでは 0 件。受信入力が Sound Card のとき（入力デバイスが設定されていれば）自動を選べる。
- **限界**: 音声にノイズが乗っている必要がある（スケルチが閉じて無音になる設定だと検出できない）。受信が弱いと
  検出が揺れる。I/Q 版より精度は劣る。実機の自動送信は未確認。

##### メッセージボックスの Signal / RX Level メーター（2026-10-10）

「Uplink window」行に 2 つのバーを追加（`Arica2Panel._update_meters()`、200 ms ごとの UI tick で更新）:

- **Signal**: ビーコンの強さ。実際の S ユニットではない。FT4 タブの「RX Level」は音声ピークの dBFS 表示で S メーターでは
  ないため、ARICA-2 向けには「FM 受信機は信号が強いほどノイズが静かになる」ことを使う。
  - Sound Card 入力: `AudioBeaconWindowDetector.signal_strength` = `1 − 音量 / ノイズ基準`（0=ノイズのみ〜1=無音）。
  - SDR 入力: `BeaconWindowDetector.signal_strength` = 線スペクトルの peak/median（dB）を 6〜30 dB → 0〜1 に写像。
  - どちらもピークホールド（毎秒 0.4 低下）して、CW のドットと休みを 1 つの水準として見せる。
  - 実録音（2026-10-09 の ARICA-2）での値: ノイズのみ 中央値 0.04〜0.06（最大 0.33）、CW 中 中央値 0.6〜0.7。
    色の境目は暫定で **<0.40 赤 / <0.60 黄 / ≥0.60 緑**。真田氏（JI1IZR）の経験則「CW 受信時に S メーターが 1 以上
    振れないとアップリンクはまず通らない」に相当する位置は、実機の S メーターと見比べて決める（**未校正**）。
- **RX Level**: 受信音声のピーク（dBFS。FT4 と同じ色分け）。Sound Card 入力のみ。音声が届いているかの確認用。

#### 受信感度: 無線機の音声には総当たりのベースバンド受信機を併走させる（2026-10-07）

10-07 15:25 のパスで、バーストがもっと聞こえたのにアプリは 1 件しか取れなかった。録音（MP3、無線機の音声）を調べると
**3 件の有効なフレーム**があり（15:23:29 `your message is renewed...`、15:25:51 `JI1IZR:N6RFMr73`、15:26:22 `CQfmPM95`）、
同じ録音を Direwolf に流し直しても 2 件（`CQfmPM95` を取りこぼす）。そこで、Direwolf の固定の復調（フィルター＋PLL）が
推測するしかない部分を**総当たりする受信機**を並走させる（`comms/aprs/g3ruh_baseband_rx.py`、numpy のみ）:

1. ゼロ位相のプリフィルターを周波数領域で掛ける（40 Hz のハイパス＋ローパス 7 通り: なし・3.0〜4.8 kHz。
   `sosfiltfilt` の 2 次 HPF／4 次 Butterworth LPF と同じ応答）
2. フィルター × サンプル位相（1 ビット 10 サンプル）× 極性 で、レベルを切り出し→G3RUH デスクランブル→NRZI→0x7E フラグ→
   アンスタッフ→FCS 検査
3. **3 通り以上の組み合わせが同じフレームを出したときだけ採用**する（`min_hits=3`）。ランダムなノイズ区間が 16 bit CRC を
   偶然通る確率は約 1/65536 で、候補は毎分数万あるため、1 回だけの一致は信用しない。本物のフレームは隣り合う位相・
   フィルターで何度も復調される。**一致数が 8 未満の弱いフレームは、さらに ARICA-2 の応答として読めること**
   （`parse_downlink()` が通る標準の AX.25 UI フレーム）を要求する（`validator`）。実録音 4 本の実測では、本物のフレームの
   一致数は 4・18・26・46、**偽のフレームは 55 分の音声に 1 件で一致数 2**（初版の `min_hits=2` で出て、3 に引き上げた）
4. 3 秒の窓を 1 秒ずつずらして処理し、同じフレームは 10 秒以内なら 1 回だけ報告（Direwolf の結果との重複も同じ辞書で除去）

実データでの結果（`ui/arica2_panel.py` の Rig Sound Card 受信にだけ有効。SDR 受信は従来のコヒーレント検波）:
最終設定（`min_hits=3`＋`validator`）で実録音 4 本（計 55 分）を通した結果: 10-07 は Direwolf 2 件 → **3 件**、10-02 は 1 件（同じ）、10-03・10-06 は 0 件で、**偽のフレームは 0**。**母数は小さい**（計 4 件）。
9/24 の IQ から作った FM 復調音声では総当たりでも 1〜3 件で、コヒーレント検波の 43 件とは約 10 倍の差があった
（FM 復調で位相情報が失われるため。音声側の工夫では埋まらない）。**最大の感度改善は「受信は SDR（コヒーレント）、送信は無線機」**
で、この構成は自前の送信音声（上記）で使えるようになった。計算量は約 0.11 倍リアルタイム（1 コア）。

#### 手動/自動

- **手動**: ボタンを押した瞬間に送信（窓が閉じていても送る。判断はユーザー）。
- **自動**: 押すと「待機中」にし、窓が開いたら 0.5 秒後に送信（残り 2.5 秒未満なら見送り）。
  窓が既に開いていて残り十分なら即送信。「待機取消」ボタンあり。SDR 入力のみ。

#### テスト

`tests/test_arica2_message_box.py`・`test_arica2_window_detector.py`（合成 IQ。scipy 不要）・
`test_arica2_panel.py`（`AprsEngine` を偽物に差替え、`qtbot` 使用）・`test_aprs_engine.py`（`tx=True`・
`send_raw`）・`test_mode_detection.py`。

#### 未解決・今後

- 実機でのアップリンク成否（特に 6 文字コールサイン、`42 F8 BD` 固定部、TXDELAY）。
- ビーコン周期と窓の起点の確認、閾値・`gap_s` の調整。
- 公式仕様（運用ソフト・パケット仕様は公式サイトで後日公開予定とのアナウンスあり）が出たら突き合わせ。

#### 画像の保存先フォルダ（2026-10-03）

自動保存・「Open Image…」の既定フォルダは `<Pictures>/FBSAT59-SSTV`（SSDV 画像は `<Pictures>/FBSAT59-SSDV`、
ファイル名は `SSDV_…`）。旧名 `GPredict-SSTV` から変更（既存ファイルは手動で移動。DB の `sstv_log.file_path` は
旧パスのまま）。

#### SSDV (CCSDS BPSK 9k6) モード（旧称 SSDV (gr-satellites)、2026-10-12 改名。ASRTU-1 / AO-123、2026-10-04 実装・実信号は未検証）

SSTV/SSDV タブの Mode に第 3 項目「SSDV (CCSDS BPSK 9k6)」（従来の「SSDV」は「SSDV (AX.25)」に改名、2026-10-04）。ASRTU-1（NORAD 61781）の SSDV（436.210 MHz、
9k6 BPSK、**AX.25 ではなく CCSDS 連結符号**: 差動符号化・RS・223 バイト）用で、Direwolf 経路（SSDV モード）では
受信できないため別モードにした。

- **経路**: SDR の IQ → `GrSatellitesBackend`（Telemetry タブと同じ。`gr_satellites 61781 --kiss_server`）→
  `raw_frame_received`（デフレーマ出力＝全 VC の 223 バイトフレーム。`--kiss_server` はトランスポートの前から
  取るので、YAML が `virtual_channels: [0, 2]` でも VC1 が来ることをコードで確認）→ `find_dslwp_packet()`（VC1、
  先頭 5 バイトを除いた 218 バイト、CRC-32 検証）→ `SsdvDecoder(dslwp=True)` → **`ssdv-dslwp -d -D`**。
- **パケット形式**（daniestevez/ssdv の DSLWP モード）: 同期バイト・コールサイン無し、ヘッダー 9 バイト
  （画像 ID 1・パケット ID 2・幅/16・高さ/16・フラグ・MCU オフセット・MCU ID 2）、ペイロード 205、CRC-32
  （**レジスタ初期値 0x4EE4FDE1**。zlib では開始値 `init ^ 0xFFFFFFFF`）。標準の ssdv（fsphil）には `-D` が無い。
- **`ssdv-dslwp` バイナリ**: https://github.com/daniestevez/ssdv（GPL-3.0、2019 年から更新なし、`master` の
  `8c726f5`）をビルドして `ssdv-dslwp` の名前で、`ssdv` と同じ探索順（ユーザー導入版→PATH→同梱）で使う
  （`find_ssdv_dslwp()`）。**CI での同梱は未実装**（`build-ssdv.yml` へ追加＋`ci.yml`/spec の同梱が必要）。無い場合は
  ステータスにビルド元を表示。
- **要 SDR**（gr_satellites は IQ 入力）。HEX の貼り付けは SDR 無しでも可（このモードでは 223 バイトの CCSDS
  フレームを探す。`SatNOGS` の Data タブの HEX など）。Telemetry タブの gr-satellites 受信と同時に使うと IQ の UDP
  ポート（7356）が衝突する。
- 画像は SSDV モードと同じ `~/Pictures/FBSAT59-SSDV` に保存。
- **未検証**: 実信号（ASRTU-1 の録音がまだ無い）。検証済みは、fork の `-e -D` で作った合成パケットを CCSDS
  フレームに包んで復元できること（`tests/test_ssdv.py`、`ssdv-dslwp` が無い環境ではその 1 件は skip）。
  436.210 MHz が YAML（435.400 MHz）と違う点は IQ 入力では無関係のはずだが未確認。
  参考: 公式受信ソフト https://github.com/BG7ZDQ/ASRTU_Series_Receiver（MIT、`libs/demod/ssdv_receiver.cpp` は
  ASRTU-1 ヘッダー 0x0322 / BY-04 0x2052 / JAMX の別 CRC 初期値 0x6AAAC1C5 も扱う）。

#### FT4 送信を WSJT-X と同じ仕組みにした（2026-10-05）

RS-44 実パスで FBSAT59 の FT4 送信だけが一度も QSO にならず、送信波形（`ft8code` とビット列一致・
WSJT-X 本体の `jt9 --ft4` で復号可）・再生ログ（アンダーランなし）に問題が見つからなかったため、
「音声が実際にコーデックへ届くまでの仕組みとタイミング」を WSJT-X のソース
（`Modulator/Modulator.cpp`・`Audio/soundout.cpp`・`widgets/mainwindow.cpp`・
`widgets/helper_functions.cpp`・`lib/ft4/gen_ft4wave.f90`）と一致させた（Issue #26 の経緯は破棄）。

**波形（変更なし・一致を確認）**: WSJT-X の `gen_ft4wave`（Fortran）を gfortran でビルドし、
同じトーン列から生成した波形と `symbols_to_audio()` の出力を比較 → 最大差 0.002（float32 精度）。

**再生**（`src/comms/qt_audio_out.py`）:
- PortAudio（`blocksize=12000`、float32）を廃止し Qt の `QAudioSink`（専用 `QThread`）。WSJT-X と同じく
  デバイスの `preferredFormat()` を元に 48 kHz / 符号付き 16 ビット / 1 チャンネル（Mono 設定）にし、
  バッファサイズは指定しない（`default_tx_audio_buffer_frames = -1` = Qt 任せ）
- バースト全体を C++ の `QBuffer` に載せる（Qt の音声スレッドが Python を呼ばない＝GIL の影響なし）
- TX Level は `sink.setVolume(10^(-dB/20))`（50 ms ごとに反映。WSJT-X の `setAttenuation` 相当）
- バーストごとに sink を作り直し、終了は `reset()` + `stop()`（`SoundOutput::stop()` と同じ）

**送信シーケンス**（`ui/ft4_tab.py` の `_TxWorker.run()`）:
1. スロット先頭で PTT ON → **100 ms** 待ち（`TransceiverBase.cpp` の `msleep(100)`：Rx→Tx の切り替え中は CAT を処理できない無線機があるため。PTT OFF の後にも同じ 100 ms がある）→ さらに **20 ms** 後に再生開始（`mainwindow.cpp`: FT4 は `ms_delay=20`）
2. 開始時の「周期内 ms」`mstr` で、音声が周期の **300 ms** 地点（`Modulator.cpp`: FT4 `delay_ms=300`）に
   来るよう先頭に無音を挿入（`m_silentFrames`）。遅れた場合は波形の先頭を読み飛ばす（`m_ic`）
3. 音声は 5.04 秒。ストリームは終了後も止めず、送信ウィンドウ `tx_duration` =
   **1.0 + 105×576/12000 = 6.04 秒** まで PTT を保持し、その **200 ms 後**に PTT OFF し、sink を停止
4. 遅れ補償の定数（旧 `_TX_AUDIO_START_LATENCY_S`）は廃止（WSJT-X にも無い）

**差が残る点**: (a) WSJT-X は Qt 5.15、FBSAT59（PySide6）は Qt 6.11。(b) 時刻は WSJT-X が OS 時計、
FBSAT59 は `corrected_time()`（NTP オフセット 0.1 秒未満は 0 に丸めるので、通常は OS 時計と同一）。
(c) `ax100_digi_tab.py` の `_TxWorker` は未変更（PortAudio のまま）。**実機（USB コーデック）未検証。**

**Linux で必要なライブラリ（2026-10-05）**: Qt Multimedia（上記の FT4 送信再生）は、PySide6 のホイールが
同梱しない `libpulse.so.0`・`libxkbcommon.so.0`・`libXext`・`libXrandr`・`libdrm` を必要とする
（PySide6 6.11.1 の manylinux ホイールの `libQt6Multimedia.so.6` / `libffmpegmediaplugin.so` の
`DT_NEEDED` から確認）。CI の Ubuntu にこれが無く `ImportError: libpulse.so.0` でテストが全滅した。
- **AppImage**: `scripts/build-appimage.sh` がビルド機のこれらのライブラリ（`libpulsecommon` を含む）を
  AppDir の `usr/lib` に同梱し、`AppRun` の `LD_LIBRARY_PATH` に追加。ビルド末尾で `libQt6Multimedia.so.6`
  を `ldd` し、未解決があればビルドを失敗させる（libGL/libEGL はホスト提供のまま）
- **CI**: test / build-linux ジョブの `apt-get install` に追加
- **ソースから実行する場合**: 上記パッケージを `apt install`（README・CLAUDE.md のセットアップ手順に追記）
- **PySide6 6.12.1 から `libva.so.2`・`libva-drm.so.2` も必要**（2026-12-03。6.12.0 の v0.3.93 は成功、
  6.12.1 で AppImage 作成が上の `ldd` チェックにより失敗）。apt の `libva2 libva-drm2` と同梱リストに追加
- QtMultimedia は遅延 import のため、無い環境でもアプリ自体は起動し、FT4 送信時に
  「Qt Multimedia is not available」のエラーになる。**Linux 実機では未検証**

#### FT4 QSO の自動ログ・Log QSO ボタン・ADIF の周波数（2026-10-06）

2026-10-06 の RS-44 パスで 2 QSO 成立したが、ADIF エクスポートがファイルを作らなかった。原因は
`ft4_log` が **0 件**だったこと（QSO のログは「Log QSO」ボタンを押したときだけ書かれる仕様で、
1 件目は押す前に次の CQ へ進み、2 件目は相手の 73 が来ず LOGGED に届かなかった）。エクスポートの
ダイアログは該当 0 件だと Export ボタンが灰色のままで、何も表示されなかった。

- **自動ログ**: RR73 の送受信が済んだ時点でログする。自局の RR73 は**送信完了時**（`_on_tx_finished`、
  CONFIRM 状態）、相手の RR73/73 を受けた QSO は**受信時**（`_auto_advance_qso` が LOGGED を検出）。
  `Ft4QsoSession.logged` で 1 QSO 1 回だけ書く（RR73 の再送や後続の 73 で二重にならない）。
  自動ログ後も QSO はそのまま続き、相手の 73 で通常どおり完了する
- **Log QSO ボタン**: 自動ログされていない直前の QSO があれば常に押せる（`Ft4QsoManager.loggable_session`）。
  新しい QSO を始めたり Clear しても、ログされていない QSO は `_unlogged_prev` に残る。
  進行中の QSO が完了前（CONFIRM/LOGGED でない）で、ログ待ちの前の QSO があるときは前の方を書く
- **周波数・衛星**: これまで `freq_hz` は常に 0 で衛星名も取れていなかった。QSO の各遷移時に Radio Control の
  衛星名/NORAD と、リグに最後に書いた周波数（ドップラー補正後。`RigController.last_ul_hz`/`last_dl_hz`）を
  セッションへ記録し（`_stamp_session`）、`freq_hz` = 上り（ADIF FREQ）、新設の `freq_rx_hz` = 下り
  （ADIF FREQ_RX）として保存する。`ensure_ft4_log_schema()` が既存 DB へ列を追加する
- **エクスポート**: 該当 0 件のときは「この期間に QSO はありません」と表示。FT4 の TIME_OFF・FREQ_RX も出力
- **衛星名は LoTW の標準名で保存する**（`data/lotw_names.py` の `lotw_sat_name()`）: `satellites.alt_names` の
  OSCAR 形式の別名（`RS-44`・`JO-97`・`IO-117`・`AO-91`、`CAS 4A`→`CAS-4A`）を採用し、`ISS`・`AO-95` だけは
  NORAD ID で固定。該当が無ければ DB の名前のまま。**周波数は MHz 単位に切り捨てたバンド値**（145000000 /
  435000000。`band_freq_hz()`）。ログに必要なのはバンドのみというユーザー判断（2026-10-06）
- 当日の 2 件（JF1PTU・JF6BCC）は `ft4_decode.log`/`fbsat59.log` から `ft4_log` へ復元した（衛星 RS-44 /
  NORAD 44909、上り 145000000・下り 435000000）。Q65/APRS のログの `SAT_NAME` は未対応（従来どおり DB 名）。実機未検証
- **Q65・APRS も同じ対応（2026-10-06）**: Q65 のログは従来、衛星名・周波数とも常に空だった（`set_satellite`/`set_freq`
  を呼ぶ箇所が無かった）。`Q65QsoManager` に `context_fn`（NORAD・LoTW 衛星名・バンド周波数を返す）を追加し、
  Q65 タブが Radio Control の衛星とリグの上り周波数（無ければ下り）を MHz 切り捨てで渡す。ADIF エクスポート
  （`log_export_dialog.py`）は FT4・Q65・APRS のすべてで、NORAD から `lotw_name_for_norad()` で LoTW 名に
  変換して出力する（古い行の SATNOGS 名も変換される）。APRS の UDP ログ（`aprs_tab._broadcast_adif`）も同様。
  APRS のログには周波数の列が無いため、周波数は従来どおり出力しない

#### LoTW が受け付ける ADIF にそろえた（2026-10-06）

LoTW の公式ページ（[Satellite QSOs](https://lotw.arrl.org/lotw-help/satellite-qsos/)・
[FAQ](https://lotw.arrl.org/lotw-help/frequently-asked-questions/) の「What satellites are supported by
LoTW?」）を読んで合わせた。

- **必須項目**: `CALL`・`QSO_DATE`・`TIME_ON`・**`BAND`**・`MODE`、衛星 QSO は `PROP_MODE=SAT` と
  **一覧と完全一致する `SAT_NAME`**（`AO7` は不可、`AO-7` が正）。`FREQ`/`BAND_RX`/`FREQ_RX` は必須ではない。
  従来の出力は `BAND` が無かった。`ui/adif_utils.build_satellite_record()` に一本化し、`BAND`（上り）・
  `BAND_RX`（下り）を周波数から ADIF のバンド名（`2M`・`70CM` など。`adif_band()`）で出す
- **SAT_NAME**: 一覧（110 件）を `data/lotw_satellites.py` に取り込み、`data/lotw_names.lotw_sat_id()` が
  SATNOGS 名・別名・NORAD ID から一覧の ID を決める（`DOSAAF-85`→`RS-44`、`JY1Sat`→`JO-97`、
  `GREENCUBE`→`IO-117`、`CAS-6 (TO-108)`→`TO-108`、`TEVEL2-4`→`TEV2-4`、ISS→`ARISS`）。
  **一覧にない衛星（例: AO-95）は LoTW に受け付けられない**ので、エクスポート後に警告を表示する
- **MODE**: LoTW の一覧にあるモード名のみ使う。FT4→`FT4`、APRS→`PKT`（2026-10-29 にユーザー判断で `PACKET` から変更。LoTW の一覧に `PKT` が無い、との以前の調査結果があるので、
  LoTW が拒否した場合は `PACKET` に戻す。AX100 Digi タブも同日 `PKT` に変更）、AX.25→`PACKET`、
  **Q65→`DATA`**（一覧に Q65 が無いため、汎用の `DATA` で出し `COMMENT` に `Q65` を残す）
- **DB**: 起動時に `normalize_logged_satellite_names()` が `ft4_log`/`q65_log` の既存の衛星名を LoTW の ID に直す
  （冪等）。周波数は MHz 単位に切り捨てたバンド値のまま（ユーザー判断）
- **APRS**: パケットを記録する時点で Radio Control で選ばれているトランスポンダーの周波数
  （`uplink_*`/`downlink_*` の中央を MHz 切り捨て。`data/lotw_names.band_freqs_from_transmitter()`。説明文の文字は
  書式が一定でないので使わない）を `aprs_log.freq_hz`/`freq_rx_hz` に保存し（`comms/aprs/log_db.py` が列を追加）、
  ADIF の `BAND`/`BAND_RX`/`FREQ`/`FREQ_RX` にする（430 MHz 帯のデジピーターは `70CM`）。周波数を持たない行
  （古い行・トランスポンダー未選択）は従来どおり 2 m 上下（ISS は 145.825 MHz）とする（`adif_utils.aprs_band_fields()`）
- **未確認**: 実際に TQSL/LoTW へアップロードしての受理は未検証


## FT4 ADC RX（受信側の音声ドップラー残差補正、2026-10-06 追加・実機未検証）

FT4 タブの `ADC: ☑TX ☐RX`。RX は既定 OFF、**rigctld 経由（NET モード）の FT-991 のみ**
（`HamlibNetController.supports_slot_sync`）。高仰角 RS-44 の TCA 付近（DL 35〜57 Hz/s）では
1 秒周期の CAT 追尾が鋸歯状の誤差（レート×1 s）を生み、デコードできなくなるため。

- ON にすると NET コントローラーの毎秒ループが止まり（`set_slot_sync(True)`）、CAT は
  周期同期で行う: 送信周期終了直後（PTT OFF から 1 s 後、`cat_blocked` 解除後）に DL を 1 回書き込み、
  受信周期の静かな末尾（5.4〜7.2 s）にリグを読み戻して実際のダイヤルを確定（`DialTrack.confirm`）→
  次周期が送信なら UL、受信なら DL を 1 回書く。**送信中は CAT なし、確認・再送なし。**
- 書き込む値は周期中央（+2.8 s）の理想周波数。受信音声は `rx_doppler.apply_rx_correction` で
  `dial(t) − target(t)` 分だけ解析信号ミキシングでシフトしてからデコード（波形表示は元音声）。
- 補正量が ±1500 Hz を超える場合はダイヤル記録が古いとみなして補正しない。
- ログは `ft4_decode.log` の `adc_rx ...` 行。設定キー `ft4_settings.adc_rx`。
- オフライン実験（10-01/02 の録音）では補正で 8→10〜32 デコード。ただし 55 Hz/s 以上では限界あり。

**ADC TX の UL 保持（2026-10-06）**: ADC TX が ON の間は、送信開始（`_transmit_now`）から PTT OFF 後
（`_on_tx_finished`/`_on_tx_error`）まで、**全リグ**で UL の CAT 書き込みを止める
（`RigController.set_hold_ul()`／`_held_ul()`。UL を凍結済みの `last_ul_hz` に置換するので、
同一バンド判定など既存ロジックは変わらず、書き込み閾値で自然にスキップされる）。送信中も CAT が通る
Icom/FTX-1F ではリグの UL 追尾と音声補正が同じドリフトを二重に補正していたため。DL は従来どおり追尾
（FT-991 で試験後に他リグへ拡大予定）。FT-991 は従来の `_ft991_cat_blocked()` も併用。

**FT4 Waterfall のクリックで送信周波数を変更（2026-10-07）**: `Ft4WaterfallDialog` の画像を左クリックすると、
その位置の音声周波数が `Audio Hz`（TX 周波数）に入る（WSJT-X Wide Graph の Shift+クリック相当。
QSO 中も即反映）。TX マーカーは Wide Graph と同じ赤の「ゴールポスト」（周波数〜+62.5 Hz）に変更。
Rx 周波数の概念は FBSAT59 にないため Shift/Ctrl の使い分けはない。

**FT4 Waterfall の表示を固定スケール化（2026-10-07）**: 履歴全体を固定高さへ引き伸ばす方式をやめ、
1 周期を常に同じ高さ（`_PERIOD_HEIGHT`=52 px）の帯にして、最新周期を一番上に、古い周期を 1 帯ずつ下へ
押し下げる（5 周期たまると下端から消える）。周波数目盛は WSJT-X と同じく上側のルーラーへ移動。
更新は従来どおり周期の終わりに 1 周期分がまとめて入る（周期途中の連続スクロールは受信側の
仕組み変更が必要なため未対応）。

**FT4 Waterfall の初期位置（2026-10-07）**: 初めて開くとき、メインウィンドウの真上（左端を揃える）に
くっつけて開く（`Ft4Tab._dock_waterfall_above_window`）。上に余白がない場合は画面上端に寄せ、画面右へ
はみ出す場合は収まる位置へ。2回目以降は、ユーザーが動かした位置のまま開く。

**2026-10-08 の実機パス（15:55〜）で見つかった 3 件の修正**
- **RR73 を受けても 73 を返さず TX が止まっていた**: `_auto_advance_qso` が RR73 受信で LOGGED に移った直後に
  `_on_qso_complete()` を呼び、送るはずの `… 73` を TX 欄ごと消して TX を無効にしていた。現在は 73 を
  `_final_73` として保持し、それが送信された `_on_tx_finished` で初めて TX を止める（送信中だった別バーストの
  終了では止めない）。QSO のログ記録は従来どおり RR73 受信時。
- **ウォーターフォールが補正前の音声を表示していた**: ADC RX が ON のときは、デコーダーに渡す補正後の音声を
  そのまま表示する（真っ直ぐになっていれば補正が効いている）。
- **スロット同期の CAT が TX 開始に食い込んでいた**: DL の書き込み失敗（`RPRT -5/-8`。rigctld が数秒再試行する）
  で後続のジョブが遅れ、UL の `I` が PTT ON の直後（16:00:45.06 など）に送られていた。FM モードに切り替わる
  症状はこの直後に出ており、これが最有力の原因（未確定）。`write_dl_hz/write_ul_hz/read_dial_hz` に
  ロック内で評価する `still_ok` を追加し、TX 前の周期では開始の 0.5 s 前を過ぎたら何も送らない。
  TX 前は UL を先に書く。受信周期ごとに `m` で受信モードを読み、FM 系なら `ft4_decode.log` に
  `adc_rx rx mode=… <- NOT a data-USB mode` を WARNING で残す（切り替わった瞬間の特定用）。

**ADC RX 中の UL（2026-10-08）**: TX Enable が OFF のあいだ、UL は一度も書かれていなかった（UL は「次の周期が
送信」のときだけ書く設計）。現在は TX Enable OFF のとき、受信周期の終わりに DL に続けて UL も毎周期書く。
また FT-991 の受信モード確認は、`SV` 列の完了を待つため 0.5 s 待ってから読み、間違いが 2 回続けて確認
できたときだけ `SV` を送る（早すぎる読み取りで不要な入れ替えをしていた）。

**2026-10-09 の実機パス（16:18〜）で見つかった不具合と修正**
- **TX 開始直後の CAT でリグ接続が繰り返し外れていた**: スロット同期のタイマー（100 ms）が、送信周期の最初の
  ティックで「この周期の DL が未書き込み」と判断し、PTT ON の 0.02 s 後に `F` を送っていた（毎回、16:23:00 など）。
  FT-991A は送信中の CAT に応答せず、`F` が 2 s 後に timed out → rigctld が固まる → ctld-launcher が殺す、
  という連鎖で接続が外れ、再接続も `S 1 Main` が 10 s タイムアウトして失敗し続けた。現在は、TX Enable が ON で
  その周期が送信周期のときは、ティック自体が何も出さない（DL 書き込みも読み出しも）。
- **UL を書いた直後の `f` が UL の周波数を返す**: 昨日の「UL を先に書く」順序が原因で、読み戻した DL を UL（145 MHz）
  として DialTrack に採用していた。順序を「読み出し → UL/DL 書き込み」に戻し、さらに直前に設定したダイヤルから
  200 kHz 以上離れた読み戻しは採用しない。
- **リグ接続が切れると受信（サウンドカード・周期・デコード）まで止まり、再接続しても戻らなかった**:
  `_on_rig_disconnected` が音声取り込み・スケジューラー・RX キャプチャを止めていた。現在は TX の停止だけを行い、
  受信は続ける（受信に CAT は不要）。再接続時は受信チェーンが動いていることも確認する。

## FT4 ADC RX の効果測定（2026-10-11 の RS-44 パス、17:06〜）

**結論**: ADC RX は有効。録音から再現した範囲で、補正なしはほぼ全滅、昔の 1 秒ごと CAT 追尾（エミュレーション）の
約 3 倍デコードできた。リグ制御も安定（下記）。

**実機ログ（17:10〜17:25、送信約 60 回）**
- DL 書き込み 139/139 成功、UL 書き込み 136/136 成功、受信モード確認 136 回すべて `PKTUSB`（FM・500 Hz への切替なし）。
- 接続切断・再接続の繰り返しなし（10-09 の TX 開始直後 CAT 問題の修正が効いた）。
- 17:09:36 に FT-991A の電源断（`PTT DTR off failed: Device not configured`、最初の送信の直後）。ADC とは無関係で、
  既知の「RF による USB 切断」の可能性が高い。
- 総デコード（ライブ）: 17:11〜17:25 で 104 件。QSO 3 件（E25CRF・JN2QCV・JO4JKL）。

**オフライン比較（録音 `…171032.mp3`、自局送信を除く受信周期 60 個。スクリプトは作業用で未コミット）**

| 方式 | デコード数 |
|---|---|
| 補正なし（周期ごとにダイヤルを 1 回書くだけ） | 1 |
| 昔の 1 秒ごと CAT 追尾（10 Hz 刻み・遅れ 0.3 s でエミュレーション） | 25 |
| ADC RX（本番と同じ補正） | 71（ライブ 104 件の 68% を再現） |

分ごと（補正なし / 1 秒 CAT / ADC / ライブ）の TCA 付近: 17:15 → 0/5/11/11、17:16 → 0/4/16/20、17:17 → 0/4/8/9。
この時間帯の DL ドップラーは最大 約 28 Hz/s（TCA 17:16〜17:17 頃）、ADC の補正量は最大 約 ±350 Hz。

**方法と注意**
- 録音は音声カードが渡した生音声（ダイヤル基準）。ログの `adc_rx write/read DL` からダイヤルの履歴
  （`DialTrack`）を、書き込んだ値をなめらかにつないで理想周波数を復元し、`apply_rx_correction` で補正して
  `Ft4Codec` でデコードした。「1 秒 CAT」は、同じダイヤル履歴に対し、1 秒ごとの階段（10 Hz 丸め・0.3 s 遅れ）
  のダイヤルだったとしたときの音声へ変換してデコードしたもの。
- 録音の時計がずれている（約 0.6%）ので、周期の位置合わせはライブのデコード結果を持つ 39 周期をアンカーにして
  直線近似した（残差 最大 0.5 s）。このため絶対数は控えめ。3 方式の比較は同じ位置合わせで行っている。
- 昔の方式のエミュレーションは、送信中の CAT 失敗などを含まない。実際の昔の成績はこれより低いはず。
- **TX 側の ADC は評価していない**（応答が少なかった原因とは言えない。相手が測った自局 SNR は −10〜−15 dB で、
  こちらが測った相手の SNR と同程度。当日はアクティビティ自体が少なかった）。当面、検証の予定なし。

**ADC RX を FT-991 の Direct モードにも対応（2026-10-11、実機未検証）**: `HamlibDirectController` に NET モードと同じ
スロット同期 API（`supports_slot_sync`／`set_slot_sync`／`write_dl_hz`／`write_ul_hz`／`read_dial_hz`／`read_mode_name`／
`cat_blocked`、`still_ok` による締め切り）を追加。`_FT991_DIRECT_MODEL_IDS` かつ full_duplex のときだけ有効。
- 有効中は `set_vfo_frequencies()`（毎秒ループ）と PTT ON 前の `_flush_pending_frequencies()` が何もしない。
- DL は Hamlib `set_freq(VFOA)`（`_check_rig_ok` 付き）、UL は従来どおり生 CAT `FB`（確認応答なし。成功の判定は
  書き込めたかどうかのみ）。いずれも `_rig_cmd_lock` の中で `still_ok` と TX 中ブロックを確認してから送る。
- 読み戻しは DL のみ（`get_freq(VFOA)`）。UL は読み戻さない（Hamlib が FT-991 の split 周波数を読めないため）。
  受信モードは `get_mode(VFOA)` → `rig_strrmode`（FM 系なら `ft4_decode.log` に警告）。
- Direct の UL 書き込みは、Hamlib が開いている同じシリアルポートに別のファイルディスクリプタを開いて書く
  （2026-09-30 の仮説どおり干渉の可能性あり）。ADC RX では 1 周期 1 回に減るので頻度は大きく下がるが、
  実機で `ft4_decode.log` の `adc_rx write UL ... ok=` と受信音声の途切れを要確認。

**2026-10-12 修正: Direct モード（FT-991）の ADC RX で UL が書かれない**: 別セッションで NET の
`read_mode_name()` が `still_ok` 引数を取るようになり、周期ジョブ（`_job_tail`）が `rig.read_mode_name(safe)` と
呼ぶようになったが、Direct 側は引数なしのままで毎周期 `TypeError` → 読み戻しの後ろにある UL 書き込みまで
進まなかった（ログ: `FT4: ADC RX CAT job failed`、`slot write I` が出ない）。Direct 側にも `still_ok` を追加し、
さらに読み戻しの失敗が UL/DL 書き込みを止めないよう `_read()` を例外で囲んだ。

### FT4 QSO 自動シーケンスの修正と診断ログ（2026-10-12）

17:31 の RS-44 パスの解析で、QSO が成立しなかった原因がシーケンス側にあると判明した
（ADC・CAT・受信には問題なし）。

- **ダブルクリックの返信を WSJT-X と同じにした**（`Ft4QsoManager.answer_message`）。CQ・他局同士の
  メッセージにはグリッド、自分宛てのメッセージには次のステップ（相手のグリッド→こちらのレポート、
  レポート→R レポート、R レポート→RR73、RR73→73）を返す。従来は常にグリッドを返したため、
  相手がグリッドを送ってきているのにこちらもグリッドを返し、交換が進まなかった。
- **再送上限 5 回**（`_MAX_UNANSWERED_TX`）。CQ 以外の同一メッセージを応答なしに 5 回送ると
  TX Enable を外して停止する（メッセージは入力欄に残る）。
- **診断ログ**: `ft4_decode.log` に `qso <source> state=… partner=… tx="…"` を出力。
  source は `auto`（状態機械が進めた）/`doubleclick`/`button_*`/`ignored`（自分宛てだが
  現状態では受け付けなかった）/`finished`（相手の 73 を受けて QSO が LOGGED になった。2026-10-13 追加）/`tx_enable`/`tx_disable`/`halt`/`no_reply_stop`。
  手動操作と自動処理を後から区別するためのもの。

2026-10-13 の RS-44 パス（16:00〜）の確認: CAT 書き込み 255 件すべて成功。auto/ignored/no_reply_stop のログから、
自動シーケンス（グリッド→レポート→R レポート→RR73）が想定どおり進むことを確認した。
不具合 1 件: 5 回目の送信の最中にオペレーターが別局へ切り替えても、その送信の終了時に
「応答なし停止」が発動して新しい相手への送信まで止めてしまった（JA5BLZ、16:09:36）。
入力欄のメッセージが最後に送ったものと同じ場合にだけ停止するよう修正。
日本語の停止メッセージも整えた（「応答がないまま5回送信しました（コール）— 送信を停止しました」）。

### ADC RX を FTX-1F にも拡張（NET / Direct、2026-10-13、実機未検証）

FT-991 での ADC RX の確認が済んだので、第二のリグとして FTX-1F（Hamlib model 1051）に対応した。

- **対象**: NET モードは CTCSS Method が `ftx1` のリグ、Direct モードは model 1051
  （いずれも `radio_type == "full_duplex"`）。`supports_slot_sync` で判定し、それ以外のリグは従来どおり
  ADC RX を断る（ステータス: 「ADC RX には FT-991 または FTX-1 が必要です」）。
- **FT-991 固有の処理は共有しない**（ただし「送信中・直後は CAT を出さない」は FTX-1 以外のリグ（IC-705 を含む汎用リグ）にも
  適用する）: CAT が送信中・送信直後に応答しない問題、送信後の「CAT が答えるまで待つ」
  プローブ、FM に落ちたモードの復元（`restore_rx_mode`）は FT-991 だけ。FTX-1 は送信中も CAT に答える
  （2026-09-30 確認）ので `_slot_cat_blocked()`（基底は常に False、FT-991 だけが `_ft991_cat_blocked()` を返す）
  で分けた。FT4 タブは従来どおり送信周期には CAT を出さない。
- **書き込み**: NET は rigctld の `F`（Main=DL）/`I`（Sub=UL）。Direct は Hamlib `set_freq(VFOA)`（DL）と
  `set_freq(VFOB)`（UL）で、FT-991 のような生 `FB` 書き込みは使わない。VFO 切り替え（`VS`/`set_vfo`）は
  送らない（TX が Main に戻るため。rig-specific-notes.md 参照）。
- **読み戻し**: DL のみ（NET は `f`、Direct は `get_freq(VFOA)`）。モードは `m` / `get_mode`。
- **ADC TX（UL 保持）**: 変更なし。全リグで有効。
- **次回パスで確認すること**: `ft4_decode.log` の `adc_rx write DL/UL ... ok=True`、`adc_rx read DL` が書いた値に
  追従すること（`differs from what was written` が頻出しないか）、受信モードが `PKTUSB` のままか、
  送信（Main/Sub の入れ替わり）が起きないこと、Direct で書き込みに 300 ms 以上かかる警告がないこと。

### 受信入力を PortAudio コールバックからブロッキング読み出しに変更（2026-10-13）

**症状**: FTX-1（NET モード、`USB Audio Device`）で CQ を数回送ると、送信終了時にアプリ全体がフリーズし
PTT が切れなくなった（2 回再現。1 回目は 3 回目の送信、2 回目は起動直後の 2 回目の送信）。

**原因（macOS のハングレポートと `sample` で確認）**: 送信音声スレッド（`fbsat59-tx-audio`）が
`QAudioSink.reset()`（送信終了の `reset()+stop()`）で CoreAudio の `StopIOProc` に入り、デバイスのロック
（`HALB_Mutex`）を待つ。PySide のこの呼び出しは **GIL を握ったまま**。そのロックを握っているのが受信用
PortAudio の **IO スレッド**で、Python のコールバック（`_SharedInputStream._on_audio`）を呼ぶために
GIL を待つ。GIL を握った側がロックを待ち、ロックを握った側が GIL を待つ循環待ち。メインスレッドを含む
全 Python スレッドが `take_gil` で止まり、ログも途切れる。PortAudio の再初期化（USB 再認識対策）とは
無関係（再初期化はハングの 40〜80 秒前、受信ストリーム 0 本の状態でも起きた）。
FT-991 では過去に一度も出ていない。FTX-1 の USB 音声デバイスで競合が起きやすい理由は未特定。

**修正**: `_SharedInputStream` は `sd.InputStream` をコールバックなしで開き、専用スレッド
（`fbsat59-rx-read`）が `stream.read(2400)`（50 ms）で音声を取りに行く。CoreAudio の IO スレッドは
Python に触れないので、この循環待ちは起きない。PortAudio 側のバッファは `latency=0.2 s`（GIL 待ちで
読み出しが遅れても overrun しないように）。停止順序は「リーダースレッドを止める→ストリームを stop/close」
（ロックを持たずに行う）。`_on_audio` の診断ログ（コールバック間隔・レベル・status）はそのまま使う。
`reinitialize_portaudio()` など呼び出し側の API は変更なし。

**確認**: 実機のマイクで 1.5 秒の読み出しと停止（0.2 秒で閉じる）を確認済み。FTX-1 NET で CQ を
10 回以上連続して送り、固まらないことを次回実機で確認する。

### ADC RX を IC-705 にも拡張（Direct / NET、2026-10-13、実機なし・未検証）

実機がないため、**実機で検証済みの既存手順だけを再利用**し、新しい書き込み手順は足していない。

- **Direct（model 3085）**: DL は `set_freq(VFOA)`、読み戻しは `get_freq(VFOA)`、モードは `get_mode(VFOA)`。
  UL は毎秒の追尾の汎用分岐と同じ「`set_freq(VFOB)` → 0.05 s → `set_vfo(VFOA)`」（Icom の Hamlib は UL 書き込み後に
  内部の選択 VFO が VFO-B に残り、受信が UL 側へ移る／送受信が入れ替わるため、VFO-A への復帰が必須）。
  生の CI-V 書き込みは使わない（応答の読み捨てによるデシンクの前例があるため）。**CAT は FT-991 と同様に
  送信中・PTT オフ後 1 秒は受け付けないものとして扱う**（`cat_blocked`。2026-10-13 ユーザー指示。FTX-1 だけが
  送信中も答える）。
- **NET**: rigctld 経由ではモデルが取れないので、「CTCSS Method が Hamlib standard」かつ「Icom SAT モード機でない」
  汎用リグを対象にした（Rig Settings の設定が正しい前提。IC-705 以外の汎用リグにも及ぶが、ADC RX は
  チェックを入れたときだけの機能で、書き込むコマンドは毎秒追尾と同じ `F`/`I`）。SAT モード機（IC-9100/9700 等）、
  `custom_cat` は対象外。
- **半二重**: IC-705 は受信機が 1 つ。FT4 の送受信交互運用なので、「受信周期の頭に DL、終盤（信号終了後）に
  UL」という流れに合う。
- **次にやる人へ**: IC-705 で試すときは `ft4_decode.log` の `adc_rx write DL/UL ... ok=True`、`adc_rx read DL`
  が書いた値に追従すること、**送信後に受信が VFO-B（UL 周波数）へ移っていない／送受信が入れ替わっていない**
  ことを最初に確認する。

### ADC RX を Icom SAT モード機（NET、クロスバンドのみ）にも拡張（2026-10-13、実機未検証）

IC-9100 / IC-9700 / IC-910H / IC-821H を rigctld（NET）で使う場合。**Direct モードは未対応**（次の段階。まず
9100/910H/821H（UL=`RIG_VFO_TX`）、最後に 9700（UL=`RIG_VFO_SUB`、Sub の書き込みが重い、2 回目の
`open` 後に追加の `set_func(SATMODE,1)` が必要）の順に進める予定）。

- **対象**: Rig Settings の「Icom SAT mode rig」チェック（`is_satmode`）が付いていて、選択中のトランスポンダーが
  **クロスバンド**（V/U・U/V）のとき。FT4 を使う衛星はクロスバンドだけなので、同一バンドの組は対象外で、
  `slot_sync` が自動的に False になり毎秒追尾に戻る（`set_transponder_freqs()` で `_is_same_band` が変わった時点で
  判定。クロスバンドに戻れば再び有効）。NET ではモデルが分からないので 9100 と 9700 の区別はない
  （書くコマンドは毎秒追尾と同じ `F`＝Main、`I`＝Sub で、rigctld が機種差を吸収する）。
- **送信中の CAT**: FT-991 と同様に、送信中・PTT オフ後 1 秒は出さない（`_slot_cat_blocked`）。
- **接続後の再送（Stage-2）**: 毎秒追尾は最初の UL 書き込みの直後にモード+CTCSS を再送する（衛星切り替え時の
  VFO 割り当て逆転対策。複数コマンドで時間がかかる）。これには手を入れず、**Stage-2 が完全に終わるまで ADC に
  入らない**（`supports_slot_sync` が、保留中のフラグ `_pending_mode_net`/`_pending_ctcss_hz` と、実行中の印
  `_stage2_running` の両方が空になるまで False。印はフラグを落とす前に立て、再送が終わってから下ろす）。
  それまでは毎秒追尾のまま、終わると FT4 タブのタイマーが自動で ADC に切り替える。
- **次にやる人へ**: 最初に確認するのは、`adc_rx write DL/UL ... ok=True`、送信後も Main が受信・Sub が送信の
  ままか（VFO 割り当ての逆転がないか）、`RigNet: Stage-2 mode/CTCSS resent` の後に ADC（`adc_rx write ...`）が始まること。

### ADC RX の適用範囲を「FT4 用トランスポンダー かつ FT4 タブが前面」に限定（2026-10-13）

**不具合**: ADC RX のチェックが入っていると、選択中の衛星・トランスポンダーを一切見ずに、FT4 以外の衛星
（ISS など FM 系）でも毎秒追尾が止まり、DL/UL が 7.5 秒に 1 回しか書かれなくなっていた
（FTX-1 の Direct で気づいた。ログ上は 145.799 MHz / 144.490 MHz への `slot write F/I` が 7.5 秒おき）。

**修正**: `Ft4Tab._adc_rx_context_ok()`。次の両方を満たすときだけ、ADC のスロット同期書き込みに入る。
1. 選択中のトランスポンダーが FT4 用（`MainWindow.is_ft4_transponder_selected()` →
   `comms.mode_detection.is_ft4_transmitter`、説明文に "FT4" を含むもの。月は除く）。
2. FT4 タブが開かれていて前面に表示されている（`isVisible()`）。

満たさなくなった時点（0.1 秒周期のタイマーで判定）で `rig.set_slot_sync(False)` を呼び、毎秒追尾に戻す
（`adc_rx paused (tab not in front / not an FT4 transponder)` を `ft4_decode.log` に記録）。自局の送信中は戻さない。
条件が戻れば自動で再開する。ADC の ON/OFF（チェックボックス）の設定自体は変えない。
FT4 タブが前面にないあいだも、受信キャプチャは動き続けるが、デコード音声の補正（`slot_sync` が True のときだけ
行う）は止まる。ADC TX（UL 保持）は従来どおり全リグで有効。

### ADC RX を IC-9100 系の Direct（SAT モード、クロスバンド）にも拡張（2026-10-13、実機未検証）

IC-9100 / IC-910H / IC-821H（model 3068 / 3044 / 3034）に続き、**IC-9700（3081）も同じ経路**（同日追加）。
9700 だけが違う点: UL は `RIG_VFO_TX` ではなく **`RIG_VFO_SUB`** へ書く（`_SATMODE_USE_VFO_SUB`。書き込み先は
`_write_once` が機種で選ぶ）。接続時と Stage-2 の開き直しでの追加の `set_func(SATMODE,1)`（Hamlib の
`cache->satmode` を強制する）は既存の接続処理の中にあり、ADC は Stage-2 完了後にしか始まらないので、ADC 側では
何もしない。Sub の書き込みは約 200〜266 ms と重いが、FT4 タブの窓（UL は次の送信の 0.5 秒前まで、DL は周期の約 5 秒まで）
に十分収まる。

- **対象**: SAT モードがクロスバンドで有効（`_satmode_active`）、選択中のトランスポンダーが同一バンドでない、
  full duplex、かつ **Stage-2（モード+CTCSS の再送）が完全に終わっていること**（`_pending_mode_ctcss` と実行中の印
  `_stage2_running` が両方空）。条件を外れると `slot_sync` が自動で False になり、毎秒追尾に戻る。
- **書き込み（Hamlib のみ、生 CAT/CI-V なし）**: DL は `set_freq(MAIN)`、UL は `set_freq(RIG_VFO_TX)`、どちらも
  `_check_rig_ok`。毎秒追尾の間引き（UL は 20 Hz / 15 秒など）は通らず、FT4 タブが決めた周期で書く。
  書いた VFO を `_last_written_vfo`（Main / Sub）に記録する。
- **読み戻し**: DL は `get_freq(MAIN)`、モードは `get_mode(MAIN)`。**直前の書き込みが UL（Sub）だった場合は
  読まない**（Icom の Hamlib は、Sub を書いた直後に Main を要求すると内部で VFO を切り替え、2026-07-22 に
  Lock の読み戻しでハングを再現した箇所。Lock と同じ規則）。
- **書き込み順**: 次も受信の尾では **UL → DL の順**（最後が Main になり、次の読み戻しが安全）。次が送信なら UL のみ。
  `slot_ul_before_dl`（SAT モード機だけ True）で FT4 タブが切り替える。
- **送信中の CAT**: FT-991 と同様に、送信中・PTT オフ後 1 秒は出さない。
- **次にやる人へ**: 最初に確認するのは、`Stage-2 mode/CTCSS resent` の後に `adc_rx write DL/UL ... ok=True` が始まること、
  送信後も Main が受信・Sub が送信のままか（VFO 割り当ての逆転がないか）、`adc_rx read DL` が書いた値に追従する
  こと（読み戻しが飛ばされる周期が一部あるのは仕様）、表示が UL 周波数のままにならないこと。

#### SSDV (AX.25) の Baud コンボ（2026-10-14）

SSTV タブ上部の Mode の隣に「Baud: 1200/4800/9600」を追加。**SSDV (AX.25) モードのときだけ有効**で、
SSTV・SSDV (CCSDS BPSK 9k6)・SSDV (2FSK) ではグレーアウト（SSDV 自体には固定速度がなく、衛星ごとに
1200 AFSK / 4800・9600 GMSK / 800 2FSK などが使われるため）。値は APRS タブと**同じ `app_settings`
`ax25_baud_mode` を共有**し、トランスミッター選択で説明文の `1k2`/`4k8`/`9k6` から自動設定される（無ければ
1200）。手動変更は保存され、受信中なら `restart_if_modem_changed` / `sync_sdr_baud` で再起動する。
実装: `SstvTab._on_baud_changed` / `_apply_ssdv_baud`。

### TX 周波数の変更で QSO の状態が消える不具合の修正（2026-10-15）

**症状**（1645 からの RS-44 パス、JF1PTU 局）: 相手の R レポートに自動で RR73 が返らず、RR73 ボタンも効かなかった
（「Double-click a decoded station first」）。相手の行のクリックでようやく RR73。

**原因**: `Ft4Tab._on_settings_changed` が、コールサイン・グリッド・**TX 音声周波数**のどれが変わっても
`self._qso = None`（QSO の状態機械を捨てる）としていた。ウォーターフォールのクリック（QSO 中も即反映）は
TX 音声周波数の欄を書き換えるので、そのたびに相手局とシーケンスの位置が消え、状態が `IDLE` に戻って自動進行が
止まった（ログ: 周波数変更の直後から `qso ignored state=IDLE partner=-`）。RR73 ボタンは相手局が決まっている
ことが前提なので、`IDLE` では何もしない。

**修正**: 状態機械を作り直すのは、コールサインまたはグリッドが実際に変わったときだけ（`Ft4QsoManager.my_call` /
`my_grid` と比較）。TX 周波数の変更では QSO の状態を保つ。

### IC-9700 ADC field report (2026-10-17)

An operator ran ADC (TX and RX on) on a real pass with an IC-9700 (Linux, built from source, v0.3.63
dev). No hangs or freezes; decoding worked around the maximum elevation and matched the developer's own
decodes for the same pass. The connection mode was NET (confirmed afterwards); Direct is still unverified. README en/ja list
the IC-9700 NET column as reported working; IC-705 and IC-9100/910H/821H remain unverified.

#### LASARsat（NORAD 62391）の 9k6 デジピーター（2026-10-20）

AX.25 UI の汎用デジピーター（436.925 MHz、アップ/ダウン同一周波数の半二重、GFSK 9600 baud G3RUH。衛星は受信した少し後に
再送する）。使い方は経由局に `OK0LSR` を入れる（運用者のフォーラム投稿。公式の使用規則は無い）。
- APRS タブの Via 候補に `OK0LSR` を追加。`_SATELLITE_VIA = {62391: "OK0LSR"}`: LASARsat のトランスポンダーを選ぶと Via が
  `OK0LSR` になり、他の衛星を選ぶと元の Via に戻る（戻す対象は自動設定された値のときだけ。手で変えた値は残す）。保存される Via
  はユーザー自身の値（`_saved_via()`）で、衛星用の値は保存しない。
- `community_transmitters.json` に `community-lasarsat-aprs-digipeater`（UL=DL=436.925 MHz、`FM-D`、baud 9600、description に
  "APRS"）を追加。これで APRS タブの Quick Panel Input Source に LASARsat が出て、Baud が 9600 になる。
- **未確認**: 実機の送信（9600 baud の APRS 送信自体が未確認）、受信ログへのテレメトリー（`OBC,…` 等 APRS でないフレーム）の
  混入の見え方。

### Foresail-1p（NORAD 66778）の Skylink デジピーター（2026-10-20）

Message Box/Digipeater タブのプロトコル「Foresail-1p digipeater (Skylink)」（`src/ui/foresail1p_panel.py`
＋ `src/comms/foresail/`）。437.125 MHz・9600 baud GMSK の上り下り同一周波数。SATNOGS の送信機
`Mode U/U - GMSK9k6 - Digipeater - Skylink`（`is_foresail1p_digipeater_transmitter()`。NORAD 66778/98467）で選ばれる。
**受信は SDR の I/Q か無線機のサウンドカード（パネル上部のラジオボタン、ARICA-2 と同じ。設定 `rx_source`）、送信はリグのサウンドカード出力**。

**仕様の出典**: ICD「FS1p Space/Ground Interface Control Sheet」V2（2026-02-23）第 4 章、SatNOGS `foresail1p.ksy`、
Aalto の公開ソース（github.com/aaltosatellite/skylink の `repeater_frame_bytes.py` / `repeater_frame_wav.py` / `src/`）。

- **経路**: AX.25 UI フレーム → Skylink フレーム（VC 3・認証なし）→ AX100 の ASM+Golay フレーム（`ax100digi.frame`
  を流用）→ NRZ GMSK。VC 0〜2 は認証付きで他局は使えない。
- **非標準な AX.25（衛星側の修正不能バグ）**: HDLC フラグ 0x7E なし・ビットスタッフィングなし、FCS は CRC-16/X.25 の
  **MSB が先**、衛星の再送は FCS の**第 2 バイトだけ**正しい、Skylink のフレーム CRC フラグ付きで送ると受理されない
  （衛星からの再送には付く。CRC-32、BE）。宛先は `OH2F1S / APRS / ALL* / BEACON / CQ*`、制御 0x03・PID 0xF0、全体 128 B 以内。
- **PHY（実フレームで確認）**: 同期語 `0x1ACFFC1D`、Golay の 12 bit は**長さのみ**（フラグ bit は 0）、CCSDS スクランブラ、
  **従来基底**の RS(255,223)（libfec の `decode_rs_8`。`reed-solomon-ccsds` の `dual_basis=False`。既存の AX100 は
  `dual_basis=True` が既定）。`ax100digi.frame` に `syncword` / `forced_flags`（フラグを強制）/ `rs_dual_basis` /
  `decode_frame_at()` を追加した（既定は従来どおり）。
- **受信（`comms/foresail/rx.py`）**: `coherent_msk` のコヒーレント MSK 検波（`raw_bit_streams()` を追加）の生ビットから
  同期語を探し、Golay・スクランブラ・RS で復号。0.4 秒ごとに直近 1.6 秒を処理（遅延は約 0.4 秒）。極性は両方試す。
  **実録音（2026-10-18 01:32 UTC・S/N 約 11 dB）で、gr-satellites が読んだ 2 フレームに加え、gr-satellites が読めない
  フレームを含む計 4 フレーム（最強バースト）と、gr-satellites が 0 だった別バーストの 3 フレームを復号**。
- **サウンドカード受信（`AudioBitSource`・`ForesailAudioDemod`）**: リグの 9600 baud データ出力（FM 検波音声、48 kHz）を
  40 Hz のハイパス（＋ローパス 3 通り）→ 8 sps へリサンプル → 8 位相でスライスして、同じ同期語探索・Golay・RS へ渡す（極性は
  両方試す）。RS が検証するので誤検出の心配はほぼ無い。**実録音の I/Q を FM 検波して作った音声で、最強バーストは I/Q と同じ 4 フレーム、
  弱いバースト（I/Q のコヒーレント検波では読めた）は 0 フレーム** — 弱い信号では SDR 入力のほうが高感度。入力デバイスは Rig Settings の
  Sound Card 入力。
- **送信（`comms/foresail/tx.py`）**: 16×0xAA のプリアンブル → ASM → Golay → スクランブル → RS、NRZ（1 = 正）を
  ガウシアン整形（BT 0.5）した音声（G3RUH スクランブラは使わない）。受信器と **gr-satellites（`--use_agc` が必要）の両方で
  逆変換できることをテストで確認**（`tests/test_foresail_rx_tx.py`）。**電波では未検証**。
- **TDD（`comms/foresail/tdd.py`）**: 衛星の全フレームの拡張ヘッダ `44 <window u16> <remaining u16>`（ms）から窓の終わりを
  求める。実録音では窓の終わり = **フレーム先頭時刻 + remaining**（4 ms 以内で一致）、次の窓は約 1.02 秒後（窓 250 ms・
  ギャップ+テール 約 518 ms）、ビーコンは約 60 秒ごと。Auto は窓の終わり + ガード（既定 300 ms）後に送る。

**未確認・後で調整する点**: ①ガード時間（窓の後どのくらいで衛星が受信状態になるか非公開）②拡張ヘッダなし（TDD 拡張を付けない）
で衛星が受け付けるか。付けると衛星の窓の信念が更新される ③地上局識別子（既定 `PyGS`＝Aalto のテストツールと同じ。
衛星の識別子 `OH2F1S` と同じものは受信側が捨てる）④音声の極性・レベル・整形（リグの FM データ入力で 9600 baud の偏移
±2.4 kHz になるように TX Level を調整）⑤衛星が実際に中継するタイミング（「次の空き窓」）⑥VC 3 の下りの実フレームは未受信
（フレーム CRC-32 の検証は仕様どおりだが未確認）。

**ICD と実フレームの食い違い**: ICD は UHF=(3,5)・ADCS=(3,4) と書くが、実フレームは UHF=(3,4)・ADCS=(3,5)（ksy と一致、
`telemetry_formats/66778.json`）。

テスト: `tests/test_foresail_skylink.py`・`test_foresail_tdd.py`・`test_foresail_rx_tx.py`（scipy と
`reed-solomon-ccsds` が無い環境ではスキップ）・`test_foresail1p_panel.py`。

### APRS タブ: 衛星ごとのデジピーター・パス自動選択と 9600bps デジピーターの Quick Panel 掲載（2026-10-22）

- **Quick Panel の APRS 衛星リスト**（`is_aprs_transmitter`）に、説明文に "APRS" と書かれていない 9600bps
  デジピーター（KOSTKA 69935 / GRBBeta 60237 / MARINA 69920 / CroCube 62394）を NORAD ID で追加
  （`mode_detection.APRS_9K6_DIGIPEATER_NORADS`）。テレメトリー専用行（"Telemetry"/"TLM"・素の "AX.25"）は除外。
  LASARsat は説明文に "APRS digipeater" とあるため従来から載っていた。JJ1WTK 局のページで受信が
  確認できる UHF 衛星に合わせた。
- **パスの自動選択**（`aprs_tab._SATELLITE_VIA`）: ISS=ARISS / SONATE-2=DP0SNX / LASARsat=OK0LSR /
  KOSTKA=OK0KST / GRBBeta=HA2GRB / MARINA=OM9MAR / CroCube=9A0CC。各エントリの根拠は同ファイルのコメント。
  **KOSTKA・GRBBeta・MARINA・CroCube は「衛星自身のコールサイン宛て」という LASARsat/SONATE-2 と同じ
  パターンからの推定で、実機でデジピートされたことは未確認**。
- **載せなかった衛星**（確認できるデジピーターのコールサインが見つからなかった）: LAPAN-A2（衛星の APRS コールは
  YB0X-1 とする論文あり）、ExseedSat-1、CSS(Tianhe)、PARUS-T1（BN0TIT-11 とする情報あり。打ち上げ失敗の報も）、
  RIDU-Sat 1（別名 YH1SUP）、UiTMSAT-2、SCION-X（別名 BN0SCX）、KOYO、GuaraniSat-2（ZP5XSN。未打ち上げ）、
  LilacSat-2、PCSAT（W3ADO-1。ビーコン送信元としてのみ確認）。これらは Via を変更しない。
- **パスの組み立て**（`engine.parse_via_path`）: これまで Via は「コールサイン＋SSID 0」の 1 段のみで、
  `W3ADO-1` のような SSID 付きは 6 文字に切られて壊れていた。カンマ/空白区切りの複数段と SSID（0–15）に対応
  （最大 8 段、`*` は無視、空は ARISS）。
- **APRS-IS モニター**（`comms/aprs/aprs_is.py`・`ui/aprs_is_window.py`）: 受信専用（パスコード -1）。
  `rotate.aprs2.net:14580`。衛星のコールサイン表は `SATELLITE_CALLSIGNS`。


### ERMINAZ-2 のデジピーター（2026-10-26、Message Box/Digipeater タブのプロトコル追加）

ERMINAZ-2U / 2V / 2X（AMSAT-DL、DP0PQA / DP0PQB / DP0PQC、SCID 102 / 100 / 79、NORAD 98207 / 98208 / 98209）の
デジピーターを「ERMINAZ-2 digipeater」として `ui/erminaz_panel.py` ＋ `comms/erminaz/`（`frames.py`・`tx.py`・`rx.py`）に実装した。
**送信は電波では未検証**（アプリ自身の受信器で往復できることをテストで確認しただけ）。

**仕様の出典**: DL7NDR の地上局（GNU Radio フローグラフ。community.libre.space/t/erminaz-2-digipeaters/15503 の添付 zip）、
AMSAT-DL の衛星ファームウェア（gitlab.com/amsat-dl/erminaz/erminaz-comms-sw の `digipeater.c`・`telemetry.c`・`conf.h`）、
SatNOGS `erminaz2.ksy`。フローグラフのコードを読んで組み立てを再現した。

- **アップリンク**（TC フレーム、バイパス・VCID 1）: `20 <SCID> 04 <全長-1> 00 c6` ＋ スペースパケット（`12 58 c0 00 <長さ-1>`、APID 600）＋
  データ `<ラジオ設定 u16> <宛先 6> <発信元 6> <本文> 00` ＋ CRC-16/CCITT-FALSE（全体）。コールサインは ASCII 6 文字、NUL 埋め（SSID なし）。
  ラジオ設定 `0xA80C` = 衛星が再送するときの設定（PA ON・出力指数 5・FSK・RS・9600 baud）。本文は最大 66 文字（ファームの 81 バイトバッファ
  − 設定 2 − コール 12 − NUL 1）。全体は 95 バイト以内（`OSDLP_MAX_TC_FRAME_SIZE`）。
- **PHY**: TC フレーム → RS(255,223) **従来基底**（短縮）→ CCSDS スクランブラー → プリアンブル（0101…、既定 128 bit）＋ ASM `0x1ACFFC1D`
  （Golay の長さフィールドなし）→ GMSK。リグの FM データ入力が変調するので、送信音声は Foresail-1p と同じガウシアン整形（BT 0.5）の NRZ。
- **ダウンリンク**: 223 バイトの TM フレーム（RS 復号後）。APID 600 のスペースパケット（フレームの offset 6）の先頭が `<ラジオ設定> <宛先> <発信元> <本文>`。
  衛星は `DIGIPEATER ON` のビーコンを 45 秒ごとに出す（`ALL` 宛、発信元は衛星のコール）。
- **受信**: SDR は I/Q を FM 復調（48 kHz）、サウンドカードは FM 検波音声を、`comms/foresail/rx.py` と同じスライサー（8 タイミング位相・
  ローパス 3 通り・両極性）に通す。**コヒーレント MSK 検波は使わない**（変調指数が 0.5 と分かっておらず、yml の偏移は 4800 Hz = h 1.0）。
  テストで h = 0.5・1.0 の両方の I/Q と、両極性の音声から復号できることを確認。
- **同梱 satyaml**（`gr_satellites_extra/ERMINAZ-2*.yml`）: DL7NDR の定義（偏移 4800・従来基底・深さ 1・同期語しきい値 4・フレーム 223）と一致
  することを確認し、`RS interleave depth: 1` と `syncword threshold: 4` を追加した。
- **翻訳**: 新しい UI 文字列は英語のまま（`.po` は未更新。既存の `.po` がすでに大きく古く、マージすると無関係な差分が 3600 行出るため）。

**未確認**: ①アップリンクが衛星に受理されるか（電波で未送信）②ガード時間・送信タイミング（衛星が受信する条件は未確認）
③実信号での受信感度（スライサー方式は SDR コヒーレント検波より弱信号に不利）④ SSDV・ファイル転送（APID 500・700/701）は未対応。

テスト: `tests/test_erminaz_digipeater.py`（フレーム構造・CRC・往復）、`tests/test_erminaz_panel.py`。

#### ERMINAZ-2 の SSDV（2026-10-26、SSDV タブのモード「SSDV (ERMINAZ-2 9k6)」）

- **仕様の出典**: ファームウェア（`erminaz-comms-sw` の `ssdv.c`・`telemetry.c`・`conf.h`）と OSDLP ライブラリ（`osdlp_tm.c`）。
  SSDV は **FEC なしの標準 SSDV（タイプ 0x67、256 バイト、ペイロード 237、CRC-32）**。コールサインは衛星のもの（DP0PQA/B/C）に書き換えて送られる。
  1 パケット = スペースパケット（APID 500、VCID 1、データ 256 バイト）。`/PIC3` の画像を順に送り、画像の間に約 60 秒（既定 45 枚）、
  SD が使えなければ AMSAT-DL のロゴ。開始は HMAC 認証付きコマンドなので**地上局は受信専用**（AMSAT-DL が SSDV をオンにしたときだけ送られる）。
- **フレームをまたぐ**: スペースパケット 262 バイトは TM フレームのデータ部（223 − 6 − OCF 4 = 213 バイト）に入らず 2 フレームになる。
  先頭ヘッダー位置（FHP）= 0 が開始、続きのフレームは FHP = 続きの長さ（残りはアイドル `0xE0`）、データ部がすべて続きなら `0x7FF`、`0x7FE` は破棄。
  `comms/erminaz/spp.py` の `TmReassembler`（VCID ごと）が再構成し、`ssdv_packets()` が APID 500・256 バイトを取り出す。欠けた場合は破棄する。
- **経路**: SDR の I/Q を `comms/erminaz/rx.py`（デジピーターと同じ FM 復調＋スライサー）で復号し、再構成して `validate_packet()` で CRC を確かめ、
  既存の `SsdvDecoder`／パケット保管庫に渡す。**SDR 専用**（サウンドカード入力は未対応）。**Fast デコード**（速度「高速」＋「Decode IQ Recording…」）は `ErminazFileDecoder`（`comms/erminaz/rx.py`）が
  IQ 録音（WAV）を `ErminazRxStream` に流して全フレームを取り出し、再構成から先は通常と同じ（2026-10-26。合成 IQ の 3 パケット（6 フレーム）で確認。実録音は未確認）。
- **UI**: モード「SSDV (ERMINAZ-2 9k6)」（2U/2V/2X）。衛星を選ぶとモードが自動で切り替わる。**AX.25 モードからは ERMINAZ-2 を外した**
  （フレームは AX.25 ではなく CCSDS で、受信できなかった）。
- **未確認**: 実フレーム（SSDV がオンのときの受信）・TM フレームの分割規則（ライブラリのソースから読んだもの）・スタッフィング有効時の挙動。
- テスト: `tests/test_erminaz_spp.py`（分割・連続・スタッフィング・欠落）、`tests/test_sstv_tab.py`（モード・衛星・購読・パケット）。


### APRS タブ: UISS 方式のメッセージ送信と宛先の表示（2026-10-29）

**きっかけ**: SONATE-2 のパスで、JK4DHT 局から `JK4DHT>JF9SOM,DP0SNX*:UR599 PM54`（`*` = 衛星が中継した印）が
届いた。宛先欄に自局のコールが入った UISS 流の返信（本文は平文）だったが、受信ログは**宛先を表示していなかった**ため
自分宛てと分からなかった（Direwolf のログにだけ出ていた）。また、アプリの CQ/メッセージは APRS メッセージ形式
（宛先 `APRS`、本文 `:CALL     :text`）で、UISS 利用者の画面にどう出るかは未確認だった。

- **UISS 方式の送信**（`engine._build_uiss_message`、`send_message(..., uiss_style=True)`）: 宛先欄に CQ または
  相手のコール（SSID 可）を入れ、本文はそのまま送る（`JF9SOM>CQ,DP0SNX:PM86`）。C ビット等は他の送信フレームと同じ。
  APRS タブの Send Message に **Format**（APRS メッセージ / UISS 方式）を追加（`aprs_settings.msg_format` に保存）。
  SONATE-2（59112）を選ぶと UISS 方式に切り替わる。位置情報パケットは従来どおり。
- **宛先の表示**: 受信ログの行を `SRC>DEST,VIA: …` にした（平文・生パケットとも）。送信エコーも同様。
  「生パケット」は AX.25 全体ではなく**情報部**の表示なので、本文が平文のパケットでは平文表示と差が出ない。
- **FT2D の重複抑制（2026-10-28 確認）**: FT2D は同じ局から同じ内容が続くと位置情報を再表示しない（`DP>JF9SOM` 止まりに
  見える）。内容を変えた 3 本はすべて表示された。アプリの AFSK 変調・フレームは FT2D で受信できると確認済み。
- **未確認**: UISS 方式が相手の UISS で実際にどう表示されるか。

**CQ ボタンとクリック入力（2026-10-29）**: Send Message の **CQ** ボタンは To=`CQ`・メッセージ=自局の 4 桁グリッド
（Set QTH から）・UISS 方式を入力するだけで、送信は「送信」で行う。受信ログの行をクリックすると、宛先が `CQ` なら
その局のコール＋自局グリッド、自局宛て（宛先欄またはメッセージの宛先）ならそのコール＋`599` が入る。`599` を送った
相手を再びクリックすると `73` が入り、`73` を送ると記録を消す（次は再び `599`）。自局の送信エコーや他局宛ては何もしない。
自動シーケンスは未実装（次の段階）。**実機（衛星経由）では未確認。**

**QSO の記録（2026-10-29）**: `73` を**送信した時点**で 1 件記録する（`AprsTab._finish_qso`）。条件は、その相手に `599` を
送っていて、かつその相手から自局宛て（宛先欄またはメッセージの宛先）のパケットを受信していること。RST は 599/599 固定。
記録先は `aprs_log` と ADIF の UDP 送信（ADIF エクスポートにも出る）。相手のグリッドは、CQ や自局宛ての本文から
4/6 桁のロケーターを読み取る。従来の「APRS メッセージ形式の返信を受信した時点で記録」の経路はそのまま残し、そちらで
記録済みの相手は 73 で二重に記録しない。UISS 流の返信（本文が平文）は従来経路では記録されないので、この 73 経路で記録される。

`aprs_log` に `gridsquare` 列を追加（相手のロケーター。73 で記録した QSO が保存し、ADIF 書き出しの GRIDSQUARE に使う。
緯度経度から求める従来の経路は、この列が空のときのフォールバック）。

**受信パケット欄はライブ受信のみ（2026-10-29）**: APRS タブを開いたとき、`aprs_log`（実質 QSO ログ）の直近 200 件を
受信パケット欄に読み込む処理を廃止した（`_load_log_from_db` 削除。FT4 タブと同じく開いた時点は空）。QSO の記録・
「QSOs logged」の件数・ADIF エクスポートは従来どおり `aprs_log` を使う。

**CQ ボタンは入力と同時に送信（2026-10-30）**: CQ ボタンを押すと To=`CQ`・メッセージ=自局グリッド・UISS 方式を入力し、
そのまま送信する（「送信」ボタンが有効なとき。無効＝送信できない状態では入力だけ）。

### APRS 送信前後の受信音声の記録（2026-10-31、Issue #35 の診断用）

ISS のデジピーター経由で APRS を送信したあと、自局パケットのエコーが受信できない、という報告
（大澤さん・Issue #35。小池も SONATE-2 で同じ経験）の切り分け用。Direwolf は復号できたフレームしか報告しないため、
エコーが「届いていない」のか「届いたが復号できなかった」のかが、従来のログでは区別できなかった。

- `src/comms/aprs/tx_audio_log.py` の `TxAudioRecorder`: Direwolf へ流す受信音声（`AudioBridge._rx_callback`）を 12 kHz に
  間引いて直近 60 秒だけ保持し、送信（`AprsEngine._transmit` → `_on_tx_finished`）ごとに **PTT 5 秒前〜PTT 切断 12 秒後**を
  FLAC で `<Logs>/aprs_tx_audio/tx_<時刻>_on<秒>_off<秒>.flac` へ保存する（新しい 60 件のみ保持）。ファイル名の `on`/`off` は、
  ファイル先頭から PTT 入/切までの秒数。保存結果は fbsat59.log に `TX audio log: saved ...` として残る。
- 解析: FLAC を `soundfile` で WAV に変換し、Direwolf の `atest` で復号する（12 kHz でも復号可。WAV は 48 kHz へ変換しなくてよい）。
- `AudioBridge` の Direwolf コンソール読み取りは、開始と終了（読んだ行数）を `direwolf.log` に残すようにした。soundcard 経路で
  `direwolf.log` が空だった（Windows、Issue #35）原因が、stdout パイプのバッファリングなのかを切り分けるため。0 行なら、
  復号は動いているのにコンソール出力だけがバッファに留まっている。
- 送信前は何も録音しない（送信が無ければ保存されない）。ログの ZIP が大きくなりすぎないよう、1 回の送信で約 200 KB 程度。

### PortAudio 再構築のたびに保存済みデバイス番号を直す（2026-11-02、Issue #35）

アプリ自身が、送信タブを開くとき・Rig Settings を開くとき・出力が開けないとき
`AudioDeviceManager.reinitialize_portaudio()` で PortAudio のデバイス一覧を作り直す。
一覧が作り直されると番号が変わることがあり、起動時にしか番号を直さない対策では、
起動後の再構築で DB の番号が古いままになる（大澤さんのログ: 起動55秒後の再構築で
`device=15`＝入力用ドライバーを出力に使い送信失敗。Rig Settings を開き直すと復旧）。
`main.py` が `set_heal_connection(conn)` で DB 接続を登録し、再構築成功のたびに
`heal_soundcard_settings()` で名前から番号を探し直す。実機（Windows）では未確認。
**未対応**: 再構築後に開き直す共有入力ストリームは、古い番号のままで開く
（受信側は別途の確認が必要）。

### APRS タブの定型メッセージ（2026-11-02、Issue #35）

Send フォームの Message 欄の右に、定型文のプルダウンと編集ボタン（✎）を追加した。選ぶと Message 欄に入るだけで送信はしない
（誤送信防止）。`{grid}` は自局の 4 文字グリッドに置き換わる。既定は `{grid}` / `599 {grid}` / `599` / `R TU 73` / `RR73` / `73`。
編集ダイアログは 1 行 1 件で、「初期値に戻す」あり。保存先は `app_settings` の `aprs_message_presets`（JSON）。
`599` と `73` を単独で送ると既存の QSO ログ処理（`_sent_report` / `_finish_qso`）が働く。実装: `ui/aprs_presets.py`。画面での目視確認は未実施。

## APRS 送信を Direwolf 本体で行う（2026-11-05、Issue #35 対応）

自前の AFSK/G3RUH 音声（`ax25_tx.py`）は Direwolf とバイト・スペクトルがほぼ同一だったが、
SoundModem/UISS 受信側でデコードされない報告（大澤さん、IC-9700/IC-705）が解消しなかったため、
APRS タブの送信は **Direwolf が音声を作って再生する**方式に変更した（`comms/aprs/direwolf_tx.py`、
`DirewolfTxWorker`）。**自前生成（`ax25_tx.py` / `afsk_tx.py`）と APRS タブの TX Level スライダーは
同日削除した**（試験を重ねても SoundModem 側で受信できず使い物にならなかったため。フォールバックも
無し）。Direwolf が無い・起動できない場合はエラー表示のみ。`g3ruh_tx.py` と `PttAudioTxWorker` は
ARICA-2/Foresail-1p/ERMINAZ-2 パネルが使うので残してある。

**ARICA-2 パネルの送信も同日 Direwolf に切り替えた**（payload 19 バイトを KISS で渡す。Direwolf は
`(Not AX.25)` と表示するが任意バイト列をそのまま送信し、HDLC+FCS+G3RUH 4800 を付ける。Mac で
旧生成器と同じ波形のビット幅分布になることを確認。実機・受信側デコードは未確認。TX Level スライダーも削除）。
**Foresail-1p（Skylink）・ERMINAZ-2（CCSDS TC）・AX100 Digi（ASM+Golay）は HDLC ではないため KISS に入れられず、
従来どおり自前生成のまま**。

確定した事実（Mac で VB-Cable ループバック録音して確認）:
- **RX 用 Direwolf（`ADEVICE stdin null`）では送信できない**。入力が `stdin` だと出力デバイスは
  開かれず、`[0L]` は出るが音は出ない。送信は**入力・出力とも実デバイスの別プロセス**を、
  1 フレームごとに起動して行う（入力は Sound Card 入力、未設定なら出力と同じデバイス）。
- ADEVICE は**デバイス名**で指定（番号は不可、`not found`）。名前は PortAudio のもの。Windows は
  WinMM の 31 文字切り詰めがあるため両方を試す（Windows 実機は未検証）。
- conf の有効範囲: `KISSPORT` は 1000〜10000（`KISSPORT 0` を先に書くと既定 8001 を無効化。RX 側 Direwolf
  と衝突しない）、`SLOTTIME` は 5 以上、`PERSIST 250`。`-c` はカレントからの短い相対名にする
  （長い絶対パスは黙って無視される）。
- PTT は Direwolf 自身の出力 `PTT 0 = 1` / `PTT 0 = 0`（起動引数 `-d o`）に合わせてリグ(Hamlib)を
  入れる/切る。PTT 開始は KISS 送信の約 0.3〜1 秒後でばらつくため、固定待ちにせず必ずこの行を待つ。
  `[0L]` は送信の途中で出るので終了の合図に使ってはいけない。無変調キャリアは出ない
  （**「PTT hold」（PTT 0 = 0 の後に待つ設定）も 2026-11-06 に削除**（TxTail で足りるため）。**「PTT lead」も同日削除**: 実装されたことは一度もなく、
  PTT を音声の開始に合わせて入れる設計では意味を持たない。以前この行に書いていた「TXDELAY に足す」は誤り。
  APRS の既定値は TxDelay 300 / TxTail 100 ms（Direwolf 標準・PTT は送信終了後すぐ切る）。
  旧版が保存した `ptt_lead_ms` / `ptt_tail_ms` は読み込み時に無視される）。
- Direwolf に出力ゲイン設定は無いため APRS タブの TX Level スライダーは削除した（出力はほぼ
  フルスケール）。レベル調整は無線機側のデータ入力ゲイン/OS の音量で行う。
- 送信後の Direwolf 終了待ち（`_DRAIN_S` = 0.2 秒）: 旧版は `PTT 0 = 0` 直後に終了させており、末尾が欠けたと
  推測して 1 秒待つ修正を入れたが、待ち時間 0〜0.8 秒を掃引したデコード結果は待ち時間と無関係でばらついた
  （録音経路自体が不安定）ため、欠けの証拠は無いと判断し最小の余裕のみ残した。PTT は音声の終わりの約 35〜55 ms
  後に切れる（測定は概算）。PTT の解除と受信復帰は終了待ちとは無関係に先に行われ、出力デバイスの占有も待ちの前に解除する。
- ループバック録音（VB-Cable + ffmpeg）自体も万能ではない: 正しい 1200 baud の WAV を往復させるとデコードできなかった
  （4800 は可）。録音のデコード可否だけで送信の良否を判断しないこと。

### APRS 送信 Direwolf の常駐化（2026-11-06、Issue #35 続報）

**Windows 実機の結果（大澤さん）**: v0.3.85 で APRS 送信が成功（IC-9700 の MON ON による
折り返しの誤認は無線機側の設定）。残った不満は (1) CQ/送信ボタンから変調キャリアまで約 2 秒、
(2) 黄色い `WinError 32`（一時フォルダ削除失敗）。

**遅れの内訳（ログ＋Mac 実測）**: Direwolf の起動 約 0.65 s ＋ **起動直後の最初の 1 フレームだけ**
Direwolf が送出を始めるまで約 1 s。CSMA 設定（PERSIST/FULLDUP）を変えても縮まない。起動から
3 s 置いてから送ると 0.05 s で出る＝フレーム毎ではなくプロセス起動後のウォームアップ。

**対策（案 A）**: `DirewolfTxSession`（`comms/aprs/direwolf_tx.py`）が TX Direwolf と KISS 接続を
保持し、**APRS タブを開いている間は起動したまま**にする。Mac 実測: 送信ボタン→PTT が 約 2 s → 0.06 s。
- `AprsEngine.enable_tx_session()`（タブ生成時）/ `prepare_tx()`（baud・タイミング・Sound Card 変更後）/
  `disable_tx_session()`（タブの closeEvent）。設定（出力/入力デバイス・modem・TxDelay/TxTail）が変わると
  `config_key` が変わり、古いセッションを閉じて作り直す（バックグラウンドスレッド）。
- 常駐中は `acquire_output` で送信サウンドカード出力を**占有**する。FT4・Q65・Message Box/Digipeater
  の各タブを開くとき、APRS 側が占有中（または起動中）なら **APRS タブを強制的に閉じる**
  （`MainWindow._release_tx_sound_card_from_aprs()`。タブの closeEvent で TX Direwolf も止まる）。
  ステータスバーに「このタブが送信サウンドカードを使うため、APRSタブを閉じました。」を 10 秒表示。
  当初は警告ダイアログだけだったが、警告だけでは送信できないままになるため 2026-11-06 に変更。
  占有していない APRS タブ（SDR 受信のみ、サウンドカード未接続で TX Direwolf が開けなかった等）は閉じない。
  `AprsEngine.tx_session_busy`（占有中 or 起動中）で判定。タブを閉じるのと起動が競合しても、
  起動完了後に閉じ直す（孤児 Direwolf を残さない）。
- 常駐セッションの送信が失敗したら 1 回だけ再起動して再送。ARICA-2 など他の呼び出し元（`session` なし）は
  従来どおり 1 フレームごとに起動・終了（ワンショット）。
- `atexit` でも閉じる（アプリ終了で TX Direwolf を孤児にしない）。
- 黄色い `WinError 32` は、Direwolf がまだ生きたまま一時フォルダを消していたのが原因。プロセスを
  終了してから `shutil.rmtree(ignore_errors=True)` に変更（セッションの `_teardown`）。
- **Windows 実機では未検証**（ConPTY 上の常駐・停止時の後始末）。

## APRS の QSO ログは「73 で成立した 1 交信 1 件」（2026-11-08）

`aprs_log` には、**自局または相手局が「73」を送った交信を 1 件だけ**保存する（`AprsTab._log_qso`）。
以前は、こちらがメッセージを送った相手からの返信を受けるたびにも 1 行保存していたため、
1 回の交信が ADIF／UDP 2333 に複数回出ていた（返信の保存処理は削除）。

- 自局が 73 を送る（従来の条件を維持: 599 を送り、相手から自局宛てを受けていること）
- 自局宛ての「73」を、先にこちらからメッセージを送った相手から受ける
- 同じ相手の交信は `_logged_calls` で 1 回に限る（自局の 73 と相手の 73 の両方が来ても 1 件）。
  その相手に新しいメッセージを送ると再び記録できる
- ADIF エクスポート・UDP 出力は、保存と同時にこの 1 件分だけが出る

## APRS 受信が Sound Card の入力デバイスを取り違える問題への対策（2026-11-08）

2026-11-08 16:20 の SONATE-2 パス: 無線機の USB を**アプリ起動後に**つないだところ、送信（CQ 約 14 回、PTT・再生とも正常）は
出たが受信音声が一度も入らなかった（ログで `no receive audio was buffered`、入力レベルのログは動いていた 3 本がすべて無音）。
FT4 はタブを開いたときに受信を始めるので起きなかったが、APRS の受信 Direwolf は**アプリ起動時**に保存済みの
デバイス番号で入力を開き、そのまま保持していた（USB が無い起動時は別のデバイスを指す）。

- `AprsEngine.restart_rx_if_input_changed()` — 保存済みの入力デバイス番号が、受信が開いている番号と違えば、受信を開き直す。
  Rig 1 接続時（`AprsTab._on_rig_connected` が先に `refresh_devices_for_tab()` で PortAudio の一覧を作り直す）と、
  `AudioDeviceManager.inputs_reinitialised` シグナル（PortAudio 再構築のたび）で呼ばれる
- 診断ログ: 入力を開くたびに `AudioDeviceManager: <owner> subscribes to input device #N (<名前>)`、受信 Direwolf の開始時に
  `APRS RX: Direwolf listens to Sound Card input #N (<名前>)`、再構築後に共有入力の番号と名前を出す
- APRS タブの「入力: …」行の右端に FT4 と同じ入力レベルメーターを追加（250 ms ごとに `AprsEngine.rx_level_dbfs()`）。
  空のままなら音声が受信側に届いていない
- **実機では未確認**（次の USB 後つなぎのパスで、上のログとメーターで確認する）

**追記（同日）APRS の受信入力は保存済みの「名前」で探す**: 受信 Direwolf を開始する・開き直すとき、保存済みの番号ではなく
`find_saved_input_device()`（名前＋ホスト API で現在の一覧から探す）で入力番号を決める（`AprsEngine._resolve_rx_input`）。
名前の入力が一覧に無ければ PortAudio の一覧を 1 回作り直して再検索し、それでも無ければ「サウンドカードの入力デバイスが
見つかりません」を出して開始しない（Rig 1 接続時に再試行）。FT4 など他タブは変更していない（問題が出ていないため）。

**追記（2026-11-08 夜）closing 73 の判定を広げた**（GitHub Issue #35、JF6BCC との交信が記録されなかった件）:
相手が UISS 形式（宛先欄に自局コール、`:` 付きメッセージではない）で `RR73` を送り、こちらが `R TU 73` を返した交信が、
「73 で**始まる**メッセージ」「ちょうど `73`」という条件に当てはまらず記録されなかった。判定を
`_CLOSING_73_RE = (?<!\d)73(?!\d)`（`73`・`RR73`・`R73`・`R TU 73`・`TU 73`）に変更し、相手の返信はメッセージ形式でも
UISS 形式（`packet.dest` が自局）でも見る。自局の送信側も同じ判定。1 交信 1 件（`_logged_calls`）はそのまま。

**追記（2026-11-09）closing 73 は「単語」として判定する**（GitHub Issue #35、大澤さんの指摘）: 数字の 73 を文のどこかに
含めば完了、という判定だと、グリッド `PM73` / `QM73`（実在）や末尾が 73 のコールサインを含む `599 PM73 402103` のような
途中の文で QSO が記録されてしまう。文を英数字以外で区切った単語に分け、`73` / `73S` / `R73` / `RR73` のいずれかに
完全一致する単語があるときだけ完了とする（`_is_closing_73()`）。`R TU 73`・`TU 73`・`73 TU` は完了、`PM73`・`JA73`・
`JCC#0731`・`173x` は完了ではない。`TU73` のようにくっついた書き方は完了と見なさない。

## ARICA-2 カメラ画像の復元（SSTV/SSDV タブ、2026-12-03 実装）

ARICA-2 の画像は要求に応じて番号付きパケット（Packet ID 1〜325、25 個ずつ）でダウンリンクされ、
研究室が公開する Python プログラム（`ARICA-2IMG_Decode_v4.py`）が JPEG に組み立てる。
**このプログラムはライセンス表記が無いので同梱しない。** 利用者がアプリからダウンロードする。

| ファイル | 役割 |
|---|---|
| `comms/arica2/image_restore.py` | プログラムの取得・検査・承認 SHA-256、パケット抽出と蓄積（`arica2_image_packets`、画像ごとの `image_set`）、KISS 書き出し、別プロセス実行 |
| `comms/arica2/script_runner.py` | 子プロセス側（標準ライブラリのみ）。プログラム先頭の `downlink_data_path` / `result_save_dir` の行を**メモリ上で**差し替えて実行し、print をログへ |
| `ui/arica2_image_panel.py` | SSDV (AX.25) で ARICA-2 を選んだときのバー。最後の新規パケットの 5 秒後と高速 IQ 復号の完了時に自動復元 |
| `ui/arica2_program_dialog.py` | Help > ARICA-2 Image Program…（ボタンは Download and Install / Install from File… / Open the team's page）。未確認の内容は SHA-256 を示して承諾を求める |

- 配布版は `main.py` が `--_fbsat59_arica2_restore` で自分自身を子プロセス起動する。プログラムが import する
  モジュールは PyInstaller が検出できないので `scripts/fbsat59.spec` の `hiddenimports` に明記し、CI の
  `scripts/smoke_arica2_runner.py` で確認する。
- プログラムは失敗しても終了コード 0 のことがある。成否は `decode_result.jpg` の有無で判定する。
- JPEG ヘッダーはプログラム内蔵のひな形だが、**画像の開始位置を含むパケットが無いと何も出力されない**。
  画像サイズの見積もりは 15 KB（約 150 パケット）。
- 画像パケットの実際の長さは **100 バイト**（2026-12-05 の運用で確認。コマンド ID 22 / 38、0.21 秒間隔、
  25 個ずつ）。`packet_id()` は 99〜104 バイト・非 AX.25・先頭ビット 0・ID 1〜325 を受け付ける。
  AX.25 の判定は**宛先と送信元がコールサインとして読める**場合だけ（画像データが偶然 AX.25 と解析され、
  実パケットを 1 個捨てた）。11/23 の録音の 101 バイト・ID 1020〜の
  フレームは画像ではない。
- 2026-12-05 の実パスで受信から復元まで動作を確認（100 個中 24 個の復号で、帯状に欠けた画像）。
- **2026-12-05 の受信改善の試み（どちらも不採用）**: この録音には衛星と無関係な広帯域の断続ノイズがあり、
  10 ms 以上重なったパケットは 53 個中 2 個しか復号できなかった。(1) ノイズ区間を弱めて二度目の復号を足す
  方法は、区間切り出しの試験では 22→25 に見えたが、**ファイル全体では 0 個増**（区切り位置の違いによる揺れ
  だった）。過去 3 録音でも重複 1 フレームのみで、2.4 Msps では 3 秒分の処理が 0.6→2.0 秒になる。
  (2) CRC を使ったシンボル誤り訂正は、内容が全ゼロと分かるパケットで検証できた 3 個中 2 個が**誤った内容で
  CRC を通った**。効果を測るときはファイル全体の復号で新旧を比べること。
- 画像要求のアップリンクは未実装。
- **CSV 取込（2026-12-05）**: SSDV (AX.25) で ARICA-2 を選んでいるとき、下部の「CSV取込…」は SSDV を探さず、
  CSV の全フレームを**古い順に** `Arica2ImagePanel.import_frames()` へ渡す（同じ ID は新しいものが残る）。
  それまでは取込が SSDV 専用で、ARICA-2 の CSV は 0 件だった。取り込み先は収集中の画像（`image_set`）で、
  CSV に別の画像の日の分が混じると「内容が変わった」警告が出る（日付での絞り込みはしない）。
- **CSV 取込で複数の画像を分ける（2026-12-19）**: 週間 CSV に古い画像（12/13）と新しい画像（12/19）が
  両方入っていると、1 つの `image_set` に混ざり、復元プログラムが「Data prior to packet_ID … is required」
  で画像を作らなかった（実 CSV で再現）。`ImagePacketStore.import_timed()`（`(時刻, フレーム)` を渡す。
  `csv_import.read_csv_timed_frames()`）は、フレームを**パス単位**（20 分以上空いたら別のパス、`PASS_GAP_S`）に
  まとめ、パス全体を「**中身が食い違わない画像**」（下記の候補のうち）へ入れ、全部と食い違えば新しい `image_set` を作る。
  食い違い＝同じ ID で**データのあるパケット**同士の中身（コマンド ID 以外）が違う場合（衛星は同じ画像を毎パス
  同じ内容で送るので、これは別の画像の印。ゼロ埋めのパケットはどの画像とも矛盾しない）。1 パケットずつ
  判定すると、食い違いが最初に見つかるまでに入れた新しい画像のパケット（ID 1〜25 など）が古い画像側に残り、
  51 個が 43 個に減ったためパス単位にした。取込後は取り込んだ全画像を順に復元し（`Arica2ImagePanel.
  restore_pictures()`、最後の画像が表示される）、現在の画像は最新のパスの画像になる。実 CSV では古い画像
  204 パケット（データ 101）と新しい画像 149（データ 51）に分かれ、両方復元できた。弱点: 1 つのパスが
  どちらの画像とも食い違わない（ゼロ埋めだけ・重なる ID なし）と最新の画像へ入る。
  **取り込み先の候補は「収集中の画像」と「今回の取込で作った画像」だけ**（同日修正）: 当初は保存済みの全画像を
  候補にしたため、修正前の取込で混ざった古い画像に新しい画像のパスが吸い込まれた（「New image…」を押しても
  再現。実機の DB で確認）。保存済みの過去の画像には追加しない。収集中の画像に合うパスはそこへ追加し、
  合わなければ新しい画像にする。
- **「保存済み画像…」に ARICA-2 の画像も載せる（2026-12-19）**: 一覧は通常の SSDV のパケット保存
  （`SsdvPacketStore`）だけを見ており、ARICA-2 は別のテーブル（`arica2_image_packets`、`image_set` ごと）なので
  載らなかった（画像履歴は再起動で消えるため、過去の画像を選んで開く手段もなかった）。`SsdvStoreDialog` が
  `arica2_store` を受け取り、`ImagePacketStore.pictures()` の各画像を「ARICA-2カメラ」の行（画像 ID＝画像の番号、
  パケット数は保存数/325）として並べる。「画像を作成」は `arica2_build_requested` →
  `Arica2ImagePanel.build_picture()` でその画像を復元して表示し、「削除」は `delete_image()`。
- **パケット数は「画像データのあるパケット」だけ数える（2026-12-19）**: 衛星は写真の範囲外の ID にも全ゼロの
  パディングパケットを送り、これも保存される（ID 1〜325 のうち写真は 26〜153 の 128 個、ほかはゼロ）。以前は
  パネルが「263 / 325 パケット」とパディングも数え、完成した写真でも 318/325 と出て欠けているように見えた。
  パネル（`ImagePacketStore.data_ids()`、ツールチップの 25 個ずつの内訳も）・保存済み画像の一覧・CSV 取込の
  メッセージ（`ImportOutcome`）・「新しいパケットが追加された」の通知は、`carries_data()`（データ部が全ゼロで
  ない）のパケットだけを数える。保存と復元の対象は従来どおり全パケット。
- **「保存済み画像…」から開いた画像の番号とパケット数を表示（2026-12-19）**: 開いた画像が収集中の画像と違うと、
  パネルは収集中の画像（空の #8 など）の「0 個」を出し続け、表示中の画像と食い違った。`build_picture()` が
  `_shown_set` を持ち、パネルの番号・データありのパケット数・ツールチップはその画像のものになり「（保存済みの
  画像）」（収集先なら「（収集中）」）を添える。新しいパケット・取込・復元・「New image…」で収集中の画像の表示に戻る。
- **「この画像を収集先にする」ボタン（2026-12-19）**: ARICA-2 のパケットには**画像の番号がない**（先頭 1 ビット＝
  搭載計算機、7 ビット＝コマンド ID、11 ビット＝パケット ID。コマンド ID 22/38 は古い画像にも新しい画像にも出る＝
  要求の種類で、画像の識別ではない）ので、`image_set` はアプリが付けた通し番号で、新しいパケットがどの画像に入るか
  はアプリに教えるしかない。保存済み画像の一覧に、**ARICA-2 の行を選んだときだけ**このボタンを出す
  （SSDV の行は衛星が画像 ID を送るので出さない）。`Arica2ImagePanel.collect_into()` が
  `ImagePacketStore.select_image()` で収集先を切り替え、「（収集中）」の表示になる。
  開いただけで自動では切り替えない（古い画像を見ただけで新しいパスのパケットが混ざるのを避ける）。
- **パケット数の分母＝その画像の大きさ（2026-12-19）**: 衛星は画像の大きさを送らず、画像ごとに違う（古い画像は
  番号 26〜153 の 128 個、12/19 の新しい画像は番号 1〜49・287〜324 にデータがあり大きさ不明）。
  `picture_total()` が JPEG の先頭（FF D8）のパケットと末尾（FF D9）のパケットの番号差から求める（JPEG の
  データ内の FF は FF 00 に置換されるので FF D8/FF D9 は印にしか現れない。印が 2 パケットにまたがる場合は、番号が連続する隣のパケットとの境目（前の末尾が FF・次の先頭が D8/D9）も調べる）。
  両方そろったときだけ「128 / 128」、そうでなければ「51 / ?」と出す（パネル・保存済み画像の一覧）。
  実機 DB で古い画像 #1〜#5・#7 は 128、新しい画像 #6 は不明（先頭・末尾とも未受信）と出ることを確認。
- **右側のサムネイルを選ぶと上部の表示がその画像になる（2026-12-19）**: ARICA-2 の履歴サムネイル
  （`_ThumbnailItem.arica2_set`）を選んでも、上部は収集中の画像（#6 など）の「51/?」のままで、画面の画像（#7）と
  食い違っていた。サムネイル選択で `Arica2ImagePanel.show_picture()`、復元完了時も `_shown_set` を更新し、
  上部の番号・パケット数・保存先は常に画面の画像のものになる。
- **画面の英語表記は picture ではなく image に統一（2026-12-19）**: ARICA-2 / SSDV の画面文言（「Image packets」
  「Image stored in …」など）と日本語 .po の msgid を picture → image に置換。コード内のコメント・識別子
  （`build_picture` 等）は変えていない。
- **ARICA-2 以外の SSDV も CSV 取込で全画像を自動作成（2026-12-19）**: 以前は取込後に「保存済み画像」の一覧が
  開き、1 枚ずつ選んで「Build Image」を押す必要があった（ARICA-2 だけ全画像が自動で作成された）。
  `_on_csv_extracted` は取り込んだ全グループを古い順に `_on_build_stored` で作成し（最新が画面に残る）、
  「N images; M built」と知らせる。一覧は後で作り直すときだけ使う。
- **ARICA-2 モードで他の画像のサムネイルを選んだとき（2026-12-19）**: 上部の ARICA-2 行がそのまま残って画面と
  食い違っていたので、`Arica2ImagePanel.show_other()` で「Image: <サムネイルの名前>」に替える。ARICA-2 の
  サムネイル選択・新しいパケット・取込で ARICA-2 の表示に戻る。
- **CSV 取り込みで衛星が分からないパケットがあるときは、保存前に衛星を確認する（2026-12-19）** —
  HADES-SA の専用形式（251 バイト）と ASRTU-1（223 バイト）以外のフレームは、フレーム自体からは
  どの衛星か分からず、取り込み時にタブで選んでいる衛星の NORAD で保存される。選択が違っていると
  別の衛星名（実例: HADES-SA の画像 48 の一部 12 個が ISS の画像として保存された）の重複画像ができる。
  `CsvExtract.unidentified`（そうしたパケットの数）と `default_norad` を持たせ、1 個でもあれば
  `SstvTab._confirm_csv_satellite()` が「N 個のパケットは衛星が分かりません。〇〇として保存します」と
  確認し、No なら何も保存しない。専用形式だけの CSV では確認は出ない。

- **サムネイルの見出しは「衛星名 #画像番号」（2026-12-19）** — 幅が狭く「HADES-SA (68446…」と
  衛星番号で切れて画像番号が見えなかったため、`thumbnail_name()`（`ui/sstv_tab.py`）が
  `HADES-SA (68446) image 48` を `HADES-SA #48` に縮める。衛星番号つきの完全な名前は
  ツールチップに残る。履歴の保存名（DB の `sat_name`）は変えていない。

- **SSTV / SSDV タブは前回のモードで開く（2026-12-19）**: 以前は毎回先頭の「SSTV」で開いた（衛星の記憶は
  モードごとに `sstv_last_satellite:<モード>` にあったが、モード自体は記憶しておらず活きていなかった）。
  `_on_mode_changed()` が `app_settings` の `sstv_last_mode` へ保存し、`__init__` の最後で保存値（コンボに
  存在するものだけ）へ切り替える（コンボ操作と同じ経路で、そのモードの受信が始まる）。無い・不明なら SSTV。

