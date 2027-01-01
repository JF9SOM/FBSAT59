# Inmarsat Aero ACARS 受信

Communications > Inmarsat ACARS タブ（`src/ui/inmarsat_tab.py`、`src/comms/inmarsat/`）。
公開の ACARS だけを表示する。音声・データの C チャンネルは `--skip-c-channel` で復調しない。

## 構成

- デコーダーは外部プログラム [inmarsat-sniffer](https://github.com/alphafox02/inmarsat-sniffer)
  （GPL-3.0。本体は GPL-2.0 のためコードは取り込まず、別プロセスで起動する）。
  検索順: `FBSAT59_INMARSAT_SNIFFER` → `~/inmarsat-tools/inmarsat-sniffer/build/` → PATH。
- SDR はデコーダーが SoapySDR で直接開く（HackRF の直結/リモート）。アプリは SDR Control を切断してから起動する。
- 表は Iridium タブと共通（`src/ui/acars_table.py`）。

## 実機で確定した注意点

- サンプルレートは 3.072 Msps 固定。デコーダー既定の 10 Msps はリモート受信が途中で止まり、
  4 Msps は間引きが割れず（4e6/48e3）サンプルを大量に取りこぼした。
- Bias-T はデコーダーの `-B` が HackRF で効かないため `--soapy-setting=bias_tx:true`。
  終了時に切られないので、アプリが停止後にデバイスを開いてオフにする。
- 子プロセスには `SOAPY_SDR_PLUGIN_PATH` / `SOAPY_SDR_ROOT` を渡さない（別の SoapySDR を使うため）。
- デコーダーの `--web` は全インターフェースで待ち受けるため使わない。そのためタブに信号強度は出ない。
- 衛星は自局位置から仰角が最も高いものを自動で選ぶ（`src/core/geostationary.py`。I-6 F1 83.5°E /
  Alphasat 25°E / I-3 F5 54°W / I-4 F3 98°W）。静止位置からの計算で、軌道傾斜によるずれは含まない。
  実受信を確認したのは I-6 F1（600 bps の 3 チャンネル）だけ。
- レーダー・ミニレーダー・衛星詳細への表示は `src/ui/inmarsat_overlay.py`。Inmarsat タブと
  レーダータブの表示中だけで、ほかのタブではタブを閉じたときと同じ表示に戻る。
  Iridium タブも同じ規則で、衛星が多いため衛星詳細は空欄にする。

## Mac でのビルド

libacars を `~/inmarsat-tools/prefix` に入れ、inmarsat-sniffer を
`-DCMAKE_PREFIX_PATH="$P;/opt/homebrew"` と `-DCMAKE_EXE_LINKER_FLAGS="-L$P/lib -Wl,-rpath,$P/lib"`
でビルドする（`$P` は prefix）。Windows は未対応・未調査。

## 機体ログ（Iridium と共通）

両タブの「機体ログ」ボタン（`src/ui/aircraft_log_window.py`、`src/comms/acars_log/`）。

- 受信した ACARS はデータディレクトリの `acars_log.db` に保存する（この PC 内のみ。画面の「ログを削除」で消せる）。
- 機体データは tar1090-db の `aircraft.csv.gz` を利用者がボタンで取得する。同梱しない
  （GitHub 上にライセンス表記がなく、元の Mictronics の利用条件は未確認）。
- 登録国は ICAO アドレスの割り当て範囲から求める（主な国のみ）。
- 図は自作のシルエット。`aircraft_photos/` に `<機体番号>.jpg` を置くと写真を表示する。
- テストは `FBSAT59_ACARS_DIR`（conftest で一時フォルダ）を使い、実データに書かない。

## 未実装

衛星の手動選択、RTL-SDR 対応、位置情報（ADS-C など）の World Map 表示、各 OS 向けの導入手段。

## 受信経路とウォーターフォール（2027-01-01）

- アプリが SDR を読み（`comms/iridium/live.py` の `LiveReceiver`）、int8 I/Q をデコーダーの
  標準入力（`-f - --format=ci8 -c … -r 3072000`）へ渡す。以前はデコーダーが SDR を直接開いていた。
  デコーダーの `--iq-zmq` と `--web` は 0.0.0.0 で待ち受けるので使わない。
- 中心周波数は衛星ごとに `comms/inmarsat/receiver.py` の `CENTER_HZ`。ゲインは AMP 0 / LNA / VGA を
  個別に設定し、停止時にアプリが Bias-T を切る。
- 同じ I/Q を `ui/iq_waterfall.py` が描く（Iridium タブと共用。Iridium は最大値保持でバーストを残し、
  Inmarsat は平均で弱い連続波を出す）。

