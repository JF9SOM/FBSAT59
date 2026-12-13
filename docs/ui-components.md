# UI コンポーネント詳細（Dashboard / Pass Chart / Autotrack / Web UI 他）

> このファイルは [CLAUDE.md](../CLAUDE.md) から分離した詳細ドキュメントです。
> 関連する機能の実装・不具合調査を行う前に必ず読んでください。常時読み込む必要はありません。

---

### カスタムFavoriteグループ設計（src/data/database.py・src/data/favorites.py）

```sql
CREATE TABLE custom_groups (
    id          INTEGER PRIMARY KEY,  -- 1-based group number
    name        TEXT NOT NULL,        -- display name (e.g. "Favorite 1")
    sort_order  INTEGER NOT NULL DEFAULT 0
);
-- 衛星 ⇔ グループは多対多（2026-09-28〜。1衛星が複数グループに所属できる）
CREATE TABLE satellite_favorites (
    norad_cat_id INTEGER NOT NULL,
    group_id     INTEGER NOT NULL,   -- custom_groups.id
    PRIMARY KEY (norad_cat_id, group_id)
);
```

- デフォルトで Favorite 1/2/3 を作成（既存 is_favorite=1 は Favorite 1 に移行）
- 右クリック → 「★ Favorite Groups」サブメニューで**複数チェック可能**（各項目は独立にトグル）。
  「Remove from Favorites」で全解除
- Settings > Custom Groups タブでグループ名インライン編集・追加・削除（削除時は当該グループの所属だけ消える）
- 所属の読み書きは必ず `data/favorites.py`（`get_groups`/`set_groups`/`toggle_group`/`remove_group`/
  `move_groups`/`load_all_memberships`）を経由する。SQL を直接書かない
- 旧カラム `satellites.favorite_group`（単一値）と `is_favorite` は**アプリでは読まない**。旧バージョンで
  同じDBを開いても破綻しないよう、`favorites.py` が「最小のグループID」「所属ありか」を書き続けるだけ
- 旧 `favorite_group` → `satellite_favorites` への移行は `database._migrate_favorites_to_multi_group()`
  （マーカー `db_migrate_favorites_multi_v1` で一度きり。再実行すると意図的な解除が復活するため）
- Web API: `SatelliteOut.favorite_groups: list[int]`、`PUT /api/satellites/{norad}/favorite-groups`
  （body `{"group_ids": [...]}` で所属を丸ごと置換。空配列で全解除）。スマホUIも複数チェック

### Dashboard タブ（src/ui/dashboard_view.py）

左2/3にズームマップ、右1/3にレーダー、下部に36pxのステータスバーを配置した統合ビュー。

#### レイアウト構造

```
┌─────────────────────────────┬──────────────┐
│  WorldMapView（ズーム）      │  RadarView   │
│  （2/3 幅）                 │  （1/3 幅）  │
├─────────────────────────────┴──────────────┤
│  ステータスバー（36px固定）                  │
│  衛星名 / EL / AZ / Range / 可視 / DL / UL │
└────────────────────────────────────────────┘
```

#### 主要な設計判断

- `QSplitter` で左右を分割。`setStretchFactor(0,2) / setStretchFactor(1,1)` + `setSizes([660, 330])` で初期2:1比率を強制
- Dashboard 表示時は Satellite Detail パネルを非表示: `currentChanged` ではなく起動時に `setVisible(False)` で初期化（`currentChanged` は初期タブでは発火しないため）
- ズームマップはグリッド線を非表示（`set_show_grid(False)`）— 衛星移動に伴う線のカクカク感を回避
- `isVisible()` チェックで非表示時の再描画をスキップ（CPU負荷削減）
- `track_data: SatTrackData | None` パラメータで Radar タブと同一のパス軌跡を表示
- レーダーの AOS/LOS 時刻表示は `set_use_utc()` で UTC/Local 切り替えに連動

#### WorldMapView への追加 API（src/ui/world_map.py）

| メソッド | 説明 |
|---|---|
| `set_show_grid(show: bool)` | グリッド線・赤道線の表示/非表示を切り替え |
| `set_zoom_region(lat, lon, span_deg)` | 指定座標を中心にズーム表示（デフォルト ±50°） |
| `clear_zoom()` | グローバルビューに戻す |

#### フットプリント描画の設計（`_draw_footprint` — src/ui/world_map.py）

**スキャンライン QPainterPath 方式**（ポリゴン方式から変更済み）:
- N=180 ラチチュードバンドを走査し、各バンドを `QRectF` として `QPainterPath` に追加
- `QPainterPath.setFillRule(Qt.FillRule.WindingFill)` で確実に全領域を塗りつぶし（OddEven 規則のワインディングキャンセル問題を回避）
- 緯度ごとに球面余弦定理で経度半幅 `dlon` を計算
- `cos(rho) = sin(lat0)*sin(lat) + cos(lat0)*cos(lat)*cos(dlon)` を解く
- `is_full_width[i]` フラグ: `dlon ≥ 180°` の行は極域を包む全経度帯 → `xl=0, xr=w` を直接設定
- Antimeridian（日付変更線）越え: `xl > xr` の行は左端・右端の2つの `QRectF` に分割
- fill: `rgba(100,200,255,140)`、outline: シアン `#00DCFF` 1.5px

**アウトラインスキップ規則（重要）**:
- `is_full_width[i] or is_full_width[i+1]` でスキップ（どちらか一方でも全幅行なら除外）
- `xl=0` / `xr=w` という人工座標が通常行の実座標と結ばれて横線になるのを防ぐ
- `and` 条件（両端とも全幅行のみスキップ）は横線を発生させるため使用禁止
- 水平幅 `abs(x2 - x1) < w/3` のセグメントのみ描画（日付変更線越えの大ジャンプを除外）
- スキップにより極境界の弧は閉じない（開いて見える）が、1.5px の細線で目立たなくする妥協策を採用（beta.32）
- 極境界を完全に閉じる根本修正は未解決。遷移点の通常行座標で水平閉じ線を引く方式を試みたが、遷移行の xl≈0/xr≈w により閉じ線自体も横線になる副作用があり断念

**ズームモードの座標整合（重要）**:
- `latlon_to_xy` は地図画像描画と同じクランプ済みlatレンジを使用する
- 地図描画: `lat_max = min(90, clat+span)` でクランプ → 実際のスパンが `2*span` より小さくなる
- オーバーレイ（衛星ドット・フットプリント）も同じ計算を使わないと、極地域で南方向にずれて見える
- `rendered_lat_span = min(90,clat+span) - max(-90,clat-span)` で y を正規化

**衛星ドットクリック**:
- `mousePressEvent` で衛星ドット中心12px以内のクリックを検出し `sat_clicked(int)` を emit
- `main_window.py` で `_world_map.sat_clicked.connect(self._select_satellite_by_norad)` に接続済み

#### デフォルト世界地図（NASA Topographic 1024px）

- `settings_dialog.get_world_map_path()`: 明示的な選択がない場合、`nasa-topo_1024.jpg` が存在すればそのパスを返す
- `main_window._apply_world_map()`: 初回起動時（ファイル未存在）はバックグラウンドスレッドで GPredict リポジトリから自動ダウンロード。完了後 `QMetaObject.invokeMethod` で再適用

### Group Pass Chart（src/ui/pass_chart.py — GroupPassChartView）

- Group タブで検索実行後に自動表示（それまでタブ非表示）
- 衛星ごとに12色パレットから自動割り当て（>12衛星は循環）
- 凡例は非表示。マウスホバーでツールチップ（衛星名＋最大仰角）
- Range選択: 4h / 8h / 12h / 24h（Target Pass Chartと同じ）
- UTC/Local 切り替えに連動

### Autotrack 設計（src/core/autotrack.py）

```sql
CREATE TABLE autotrack_lists (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    sort_order  INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE autotrack_entries (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    list_id       INTEGER NOT NULL REFERENCES autotrack_lists(id) ON DELETE CASCADE,
    norad_cat_id  INTEGER NOT NULL,
    xpdr_uuid     TEXT NOT NULL,   -- 使用するトランスポンダーのUUID
    sort_order    INTEGER NOT NULL DEFAULT 0,
    notes         TEXT DEFAULT ''
);
```

#### 切り替えロジック（AutotrackManager.check()）
1. 現在衛星が Min El 以上 → 継続追尾
2. 現在衛星が Min El 以下:
   a. 別の衛星がすでに可視 → 即座に切り替え（リスト順タイブレーク）
   b. 可視衛星なし → AOS が最も近い衛星に切り替え（リスト順タイブレーク）
3. パス途中は切り替えしない（LOS を待つ）。ただし次の早期切り替えを除く
4. 早期切り替え: 追尾中の衛星が下降して 10° を切り、リストの別の衛星が地平線上にいれば、LOS を待たずに
   切り替える（METEOR 受信が有効なときは無効）

**Min El と録音（2026-10-31）**: AOS 時の動作（録音・METEOR 受信・リグ/ローテーター自動接続）は、
進行中のパスの最大仰角が Min El 以上のときだけ発火する（`MainWindow._autotrack_pass_meets_min_el()`、
パス一覧に出るパスと同じ基準）。発火したパスの録音範囲は従来どおり AOS(0°)〜LOS(0°) の全体。
低いパスは見送り、20 分間は再判定しない。

**早期切り替えの候補も Min El で絞る（2026-12-13）**: 最大仰角が Min El に届かないパスの衛星には
早期切り替えしない（`MainWindow._autotrack_can_take_over()` を `check(handoff_filter=)` に渡す）。
以前は、録音しない低いパスの衛星（最大 4°）へ切り替わり、最大 51° の Norby-3 の録音が
LOS の約 2 分前（仰角 10°）に打ち切られた。

#### 「Use Rotator」チェック（2026-09-19 追加）
Autotrack/Record ダイアログの Autotrack Control 枠。OFF にすると AOS でのローテーター自動
接続・LOS での切断をしない（無指向性アンテナ運用向け）。既定は ON（従来動作）。
`app_settings.autotrack_use_rotator`（`"0"`/`"1"`）に保存。Radio Control の「Rotator:」欄は
OFF かつ未接続のとき灰色「使用しない」、接続に失敗/無応答のときは赤「未接続」を表示する。
詳細は [docs/hamlib.md](hamlib.md)「ローテーター未接続なのに『Connected』（緑）になるバグ」。

#### 使用前提条件
1. **Autotrack/Record メニュー** → Autotrack Lists 枠でリスト作成・衛星登録
2. Upcoming Passes > Group タブでパス検索実施
3. Autotrack/Record ダイアログで Autotrack Control 枠のリストを選択 → Enable Autotrack をオン
4. （任意）Autotrack Timer で開始・停止時刻を設定
5. （任意）Recording 枠で Audio / IQ 録音を有効化

### スマホブラウザ Web UI（src/web/static/）

#### タブ構成
| タブ | 内容 |
|---|---|
| **Tracking** | 衛星リスト・EL/AZ・Range・レーダー |
| **Antenna** | AZ/EL 大表示・周波数・トランスポンダー選択・RIG接続 |
| **Pass Prediction** | パス予測一覧 |
| **Group Pass** | グループ検索・パス一覧 |

#### Antenna タブ（手動アンテナ追尾用途に特化）

想定ユースケース: スマホで AZ/EL を見ながら八木アンテナを手動で向け、PCでドップラー補正する運用

| 機能 | 詳細 |
|---|---|
| **AZ/EL 大表示** | 42px の大きな数字でリアルタイム表示 |
| **パス進行バー** | AOS〜LOS の進行状況（緑バー）+ LOS カウントダウン |
| **周波数（読み取り専用）** | Doppler 補正済み DL/UL 周波数とシフト量を表示 |
| **トランスポンダーカードリスト** | 衛星選択時に自動取得・カード形式で表示・タップで選択 |
| **Connect/Disconnect RIG** | スマホからリグ接続をトリガー（設定はPC側で事前設定が必要） |
| **RIG ON/OFF ボタン** | 接続済みリグの Doppler 補正 ON/OFF |
| **ROT ON/OFF ボタン** | ローテーター接続時のみ表示 |

#### コンパス連動（レーダー North-Up / Compass 切り替え）

- レーダー画面右上の「N↑ North Up」ボタンで切り替え
- **Android**: HTTP でも動作（即時切り替え）
- **iOS 16+**: HTTP では `DeviceOrientationEvent` が無効（Apple のセキュリティ制限）。HTTPS が必要
- **iOS 13–15**: 許可ダイアログ後に使用可能

#### RIG 遠隔制御アーキテクチャ（src/web/rig_state.py）

```python
# RigWebState — Qt UI スレッド（書き込み）と FastAPI スレッド（読み込み）の共有状態
rig_connected: bool      # Rig 1 接続状態
rig_engaged: bool        # Doppler 補正動作中
dl_hz / ul_hz: float    # 補正済み周波数
rig_connect_requested    # POST /api/rig/connect でセット → Qt が処理して接続
rig_disconnect_requested # POST /api/rig/disconnect でセット → Qt が処理して切断
```

**WebSocket ペイロード拡張**（`/ws/tracking` レスポンスに追加）:
```json
{
  "rig": { "connected": true, "engaged": true, "dl_hz": 435611234, "mode": "SSB" },
  "rot": { "connected": false }
}
```

**REST エンドポイント**:
- `POST /api/rig/connect` `{norad, xpdr_uuid}` — 衛星・トランスポンダー選択＋接続
- `POST /api/rig/disconnect` — 切断
- `POST /api/rig/toggle` — Doppler ON/OFF トグル
- `POST /api/rot/toggle` — ローテーター ON/OFF トグル

---

---

## Tools メニュー（2026-10-08 追加）

メニューバーの `Autotrack/Record` と `View` の間に「Tools」（日本語: ツール）を置き、衛星通信に
役立つ Web サイトを登録・起動できる。

- 保存: `app_settings` の `tool_links` キーに JSON（`[{"name","url"}, ...]`）。未保存なら
  既定の2件（Hams.at `https://hams.at/`、Sked Prediction `https://sat.fg8oj.com/sked.php`）。
  読み書きは `src/data/tool_links.py`（`load_tool_links` / `save_tool_links` / `normalize_url`）。
  空欄の行は保存時に除外、スキームの無い URL は `https://` を補完する。
  ユーザーが全件削除した場合は空リストを保存し、既定値は復活しない（「Reset to Defaults」で戻す）。
- メニュー: `MainWindow._rebuild_tools_menu()`。クリックで既存の `_open_url_app_mode()`
  （Chrome 系アプリモード、無ければ既定ブラウザ）で開く。File > General Settings の OK 後
  （`_on_settings_accepted`）に再構築されるので再起動不要。
- 設定: General Settings の「Tools」タブ（`SettingsDialog._build_tools_tab`）。名前/URL の
  2列テーブルをダブルクリックで直接編集。Add / Remove / Move Up / Move Down / Reset to Defaults。
- テスト: `tests/test_tool_links.py`

---

## Help > AI Help…（2026-10-09 追加）

ヘルプメニュー先頭の「AI Help…」（日本語: AIヘルプ…）。ブラウザで `claude.ai/new?q=<プロンプト>`
を開き、エンドユーザー向けガイド（[docs/user-guide/](user-guide/en/index.md)）を根拠に Claude が
答えるようにする。**アプリ自身は一切通信しない**（ボタン押下時に既定ブラウザへ URL を渡すだけ）。

- プロンプト生成: `src/core/ai_help.py`（Qt 非依存の純関数。`build_prompt` / `build_claude_url` /
  `environment_text` / `guide_urls`）。ガイドは `main` ブランチの raw URL を参照するので、ガイドを
  push すれば再配布なしで反映される。プロンプトは英語（URL エンコード後の長さを抑えるため）、
  返信言語は UI 言語に合わせて指示。URL は `MAX_URL_LENGTH`（8000）を超える場合に**質問文だけ**を切り詰める
- ダイアログ: `src/ui/ai_help_dialog.py`（質問欄・添付情報チェック4種・プロンプトのプレビュー・
  「Open in Claude」「Copy Prompt」）。`claude.ai/new?q=` は公式仕様ではないため、壊れた場合の保険として
  Copy Prompt（クリップボードへ全文。URL 長の制限を受けない）を併設
- 添付できる情報は `HelpEnvironment` のフィールドのみ（アプリのバージョン・OS・UI 言語・接続中の
  Rig/SDR の機種名）。ログ・QTH・コールサイン・IP は含めない。収集は
  `MainWindow._collect_ai_help_environment()`
- 質問内容は開発者側へは届かない（会話はユーザーの claude.ai 上）。課題の集約は、ユーザーが
  AI 作成の Issue 用要約を GitHub Issue に貼る運用
- ガイド側のルール（ガイドに無いことは推測しない・CLAUDE.md を根拠にしない）はプロンプトに埋め込み済み
- テスト: `tests/test_ai_help.py`

---

## データ保存先の変更（File > General Settings > Data Locations、2026-10-17）

IQ録音・音声録音(MP3)・METEOR画像・SSTV画像・SSDV画像・デジタル音声の保存先をユーザーが変更でき、
「Reset to default」で既定に戻せる。実体は `src/core/data_paths.py`（`app_settings` の
`data_dir_<kind>` キー。空/未設定＝既定）。各所は録音/保存の開始時に `get_dir(kind)` で解決する。
既存ファイルは移動しない。旧 Rig Settings の `iq_save_dir` は初回起動時に一度だけ引き継ぎ
（`data_dir_migrated_v1` フラグで再実行を防止）、Rig Settings 側の欄は削除した。
なお旧実装では `iq_save_dir` が IQRecorder に渡っておらず再生ダイアログの開始位置にしか効いて
いなかった（録音は常に `~/iq_recordings`）。テレメトリー/SSDVパケットはDB内のため対象外
（CSV自動書き出しは未実装）。

**フォールバックと転送（2026-10-17）**: 設定した保存先が使えない（未接続のSSD等）と、`get_dir()` が
自動で既定の保存先を返し、ステータスバーに一度だけ通知する（`set_fallback_notifier`）。macOS では
`/Volumes/<名前>` が無ければ使用不可と判定する。Data Locations タブの「Copy/Move from default」で
既定フォルダーから設定フォルダーへ後から転送できる（同名は上書きしない・移動はサイズ一致確認後に
元を削除・確認ダイアログあり・バックグラウンド実行）。

## メインウィンドウのサイズ・位置・最大化の記憶（2026-10-23 追加）

従来は `MainWindow.__init__` の `self.resize(1280, 800)` 固定で、手動で最大化しても次の起動で
標準サイズに戻っていた（GPD で指摘）。`src/ui/window_geometry.py` に保存・復元をまとめた:

- **保存**: `MainWindow.closeEvent()` の先頭で `save_window_geometry()`。Qt の `saveGeometry()`
  （サイズ・位置・最大化/全画面・画面）を base64 にして `app_settings` のキー
  `main_window_geometry` へ保存する。**正常終了時のみ**（強制終了なら前回の保存値のまま）。
- **復元**: `resize(1280, 800)` の直後に `restore_window_geometry()`。保存値が無い・壊れている・
  DB エラーのときは `False` を返すだけで、従来どおり 1280×800 で開く（例外は出さない）。
- **画面外への対策は Qt 任せ**: `restoreGeometry()` は、保存時のモニター配置が無くなっていると
  ウィンドウを今の画面内に収め、画面より大きい保存サイズは画面に収まる大きさへ縮める
  （テストが小さい offscreen 画面で縮んで失敗した理由もこれ。`tests/test_window_geometry.py`）。
- 対象はメインウィンドウのみ（ダイアログ・浮動ログウィンドウは対象外）。
- 最大化の復元が GPD（Linux のウィンドウマネージャー）で効くかは、実機で要確認。

## 最小仰角（Min El）の共有設定（2026-10-30）

Issue #34（Ohsawa）の指摘で、AOS/LOS の定義と最小仰角を分離した。

- **AOS/LOS は常に仰角 0 度の時刻**。`PassPredictor.get_passes()` は `find_events(altitude_degrees=0.0)`
  で計算し、最大仰角が最小仰角に満たないパスを一覧から外すだけ（以前は最小仰角で AOS/LOS 自体が
  決まり、既定 5 度だとパスの前後約 1 分が欠けて見えた）。
- **最小仰角は 1 か所の設定**（既定 5 度、`app_settings` の `min_pass_elevation_deg`）。Target タブと
  Group タブの「Min El」ボックスは同じ値で連動する（`PassPanel.min_elevation_changed`）。
  Autotrack/Record ダイアログの Autotrack Control 枠（Enable Autotrack と同じ行の右半分）の
  「Min El」ボックスも同じ値に連動する（`AutotrackRecordDialog.min_elevation_changed`）。
  `MainWindow._apply_min_elevation()` が `PassPredictor.min_elevation_deg`・Autotrack の
  `check(min_el=...)`・パス一覧/チャート/レーダー/AOS・LOS 通知（一覧の絞り込みに従う）へ反映する。
- `get_passes(min_elevation_deg=None)` / `get_current_pass(min_elevation_deg=None)` の `None` は
  共有値を使う。ローテーターの先回り（next-AOS）・フリップ判定は、一覧で隠れる低いパスでも
  ローテーターは追うため `0.0` を明示して絞り込みを受けない。
- Web UI（`/api/satellites/{norad}/passes`）の `min_el` も省略時は共有値。
- Group タブの結果は、ボックス変更後に Search を押すまで再計算されない（従来どおり）。

## レーダーに表示するパスの切り替え（2026-10-30）

Issue #34（大澤さん）: LOS 直後にレーダーの軌道が次のパスへ切り替わっていたが、ローテーターは
「パス前後待機時間」（Rotator Settings、`pass_margin_s`、既定 60 秒）のあいだ衛星を追い続けるため、
表示もそれに合わせたい。レーダーに出すパスを「LOS＋待機時間がまだ来ていない最初のパス」に統一した。

- デスクトップ: `MainWindow._update_selected_satellite()`（Radar タブと Dashboard は同じ `SatTrackData`）。
- スマホ Web UI: `index.html` の `pickDisplayPass()`。待機時間は `GET /api/pass_standby`
  （`rotator_settings` の `pass_margin_s`）から取得。取得済みのパス一覧を保持して毎回選び直す。
- パスチャート・パス一覧は対象外（時刻の線や一覧であり、「表示中の1パス」を選ぶ処理ではない）。
