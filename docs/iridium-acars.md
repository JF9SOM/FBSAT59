# Iridium ACARS（受信機能の開発メモ）

## 目的と方針（2026-12-15 開始）

Iridium の公開 ACARS だけを受信・表示する。秘密通信は対象外（デコードできる必要も、できるとも思わない）。
受信ソフトは gr-iridium（`iridium-extractor`）＋ iridium-toolkit（`iridium-parser.py` /
`reassembler.py`）を**別プロセス**として呼び出す（GPL コードをリンクしない）。

## 実装済み

- `src/comms/iridium/acars.py` / `pipeline.py` — 抽出器 → パーサー（`--filter IDA`）→ リアセンブラー
  （`-m libacars -a json`）の3段パイプライン。ACARS を含まない行は `parse_acars_json_line()` で捨てる
  （プライバシーの唯一の関門）。テストはスタブプロセス。Mac では実物で通し確認済み（2026-12-31、2 分の録音、終了コードはすべて 0、
  ACARS は 0 件なので ACARS の JSON 解析は実データ未確認）。
- Mac の開発用導入: conda 環境 `iridium`（`gnuradio-iridium crcmod pyproj`）、`~/iridium-tools/` に
  iridium-toolkit、libacars はソースからビルドして同環境へ（`libacars.py` は `libacars-2.so` という名前で
  読むので `libacars-2.dylib` へのシンボリックリンクが要る）。
- 抽出器には `--file-info i-<開始UNIX時刻>-t1` が必須。無いと標準入力のフレームが `stdin` という識別名になり、
  reassembler が落ちる。パーサーの絞り込み名は `IridiumDAMessage`（`IDA` は KeyError）。
- `src/sdr/raw_recorder.py` + `src/ui/iridium_tab.py`（Communications > Iridium）— HackRF の生 int8 I/Q
  （ci8）を 10 Msps で直接ファイルへ書く。1 分約 1.2 GB。SoapyRemote 経由の HackRF（`remote:driver=hackrf`）でも録音でき、ネットワーク上も CS8 で送る。\n  Windows・USB 直結の HackRF では未検証。

## なぜ専用の録音経路か

既存の IQ 録音（`SDRPipeline` → `IQRecorder`）は float32（1 サンプル 8 バイト）で、SDR のサンプルレート
選択肢は最大 3.2 MHz。Iridium 帯は約 10 MHz 幅（1616〜1626.5 MHz）なので 10 Msps が必要で、
float32 だと 1 分 4.8 GB になり Python では処理も追いつかない。`SdrDevice.start_raw_stream()` /
`read_raw()` が CS8 のまま渡す（Windows の `HackRfDirectDevice` は raw モードでコールバックが
バイト列をそのままキューへ入れる）。

## 画面のモード

最上部の「Live Mode / Recording Mode」で切り替える（既定はライブ）。もう一方のモードの部品は隠し、
動作中は切り替えできない。

## レーダー表示

タブが開いている間、レーダータブとミニレーダーは左の一覧の選択衛星ではなく、仰角0度以上の
Iridium NEXT 全機と今回のパスを表示する（`ui/iridium_overlay.py`・`core/iridium_sky.py`、2 秒ごと）。
TLE は CelesTrak `GROUP=iridium-NEXT`（`data/iridium_tle.py`）。衛星 DB には入れず `iridium_next.tle`
に 24 時間キャッシュ、失敗時の再試行は 2 時間後。無線機・ローテーター・Dashboard は変えない。

## 録音のデコード（Iridium タブ）

`📂 Decode Recording…` が `.ci8` を3段のパイプラインに通し、ACARS だけを表に出す（保存しない）。
デコーダーの場所は `comms/iridium/tools.py`（`~/<conda>/envs/iridium` と `~/iridium-tools/iridium-toolkit`、
環境変数 `FBSAT59_IRIDIUM_ENV` / `FBSAT59_IRIDIUM_TOOLKIT` で変更）。周波数・レート・開始時刻は録音の
`.json`、無ければファイル名から読む。Windows は未確認。

### ライブ受信（`comms/iridium/live.py`）

`▶ Start Live` は HackRF の生 I/Q を1MiB単位のバッファ経由で抽出器の標準入力へ流す（保存しない）。
2026-12-31 に Zero 3E 経由の 10 Msps・90 秒で受信 100%・取りこぼし 0、ACARS 2 件を実際に受信。
- 抽出器は**ライブでも `--offline`**。無いとフレーム時刻が約 65 日ずれた（抽出器側の時計基準）。
- `link_direction` は電波の向き（uplink = 機体→衛星）。表では「機体から/機体あて」と表示する。

## 受信（デコード）は衛星の TLE を必要としない

gr-iridium は各バーストの周波数（Doppler ±約 37 kHz）を自分で推定する。Iridium の衛星グループ
（TLE）は取得していない。通過予測を出したくなったときに追加する。

## 録音の取り扱い

録音には ACARS 以外の通信も入る。ファイルはローカルのみで扱い、共有しない（電波法 59 条）。
アプリは ACARS 以外を表示・保存しない設計。

## 未着手

gr-iridium のバンドル（conda-pack、CI）・インストールダイアログ・Inmarsat Aero。`docs/sdr.md` / `docs/roadmap.md` の
「Inmarsat-C (STD-C)」は「Inmarsat Aero」の誤り（要修正）。
