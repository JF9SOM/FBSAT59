# 次回の作業候補

> このファイルは [CLAUDE.md](../CLAUDE.md) から分離した詳細ドキュメントです。
> 関連する機能の実装・不具合調査を行う前に必ず読んでください。常時読み込む必要はありません。

---

## 次回の作業候補（v0.1.0 以降）

### 継続中・優先度高
0. ~~**RTL-SDR WinUSB Connect 失敗修正**~~ **→ v0.1.71 で解決済み（2026-06-25）**
1. **ドップラー補正の実動作確認** — 各種リグ（TS-2000・FT-817ND 等）での実衛星通信テスト（FTX-1F・FT-991AM・IC-9100・IC-9700・RTL-SDR/HackRF は確認済み）
1b. **AX.25 9600bps G3RUH のフィルタチューニング（実衛星パス待ち、2026-07-10 追加）** — SDR単体経由（`comms/aprs/g3ruh_demod.py`の`G3ruhDiscriminator`）・Rig+サウンドカード経由（Direwolf `MODEM 9600`）双方とも実装済みだが、実際の9600bps G3RUHデジピータ衛星での受信検証を一度も行っていない。特に`G3ruhDiscriminator`のIF帯域幅（`_IF_HALF_BW_HZ`）・偏移定数（`_DEVIATION_HZ`）はNFM音声復調のパラメータを流用した初回実装値であり、実信号でのチューニングが必要になる可能性が高い。詳細は「AX.25 9600bps G3RUH 対応」セクション参照。対象衛星のパスが来た時点で着手する
1c. **Lock（Lボタン）ツールチップに反映遅延の説明を追加（急ぎではない、GitHub Issue #19、2026-08-10 予告）** — IC-9700（satmode・USB接続）ユーザーから、手動リチューンがLock機能に反映されるまで体感5秒程度かかるという報告があり、既知の設計上のラグ（`_doppler_cycle()`は約1秒周期でリグを1回だけポーリング→次周期で補正値へ折り込み→さらに次の`_on_tick()`で画面表示に反映、という3段階構成のため最悪ケースで約3秒・平均1.5〜2秒。詳細は「Lock（Lボタン）— dial feedback設計」セクションの「既知の制約」参照）に一致することを確認済み。Issueへの返信では「近日中にツールチップへ追記する」と予告済みのため、[radio_control_widget.py](src/ui/radio_control_widget.py)の`_lock_btn.setToolTip()`（現状「DL is yours to tune manually; UL follows (inverting transponder aware).」のみ）に、この遅延（数秒程度、CATのラウンドトリップに起因）に関する一文を追記すること。あわせて、satmode機（IC-9100/9700/910H/821H）ではLock中はUL側もソフトウェアが一切書き込まず、リグ自身のハードウェアSub自動追従に委ねる設計（DLのみ読み取り）であることも、ツールチップまたは近傍のUIテキストで触れるかどうか検討する（現状のツールチップは非satmode機の挙動のみを説明しており、satmode機ユーザーには誤解を招きうる）
2. **ローテーター設定ダイアログの改善** — 接続テストボタン・AZ/ELリミット設定
3. **デバッグ用ログファイル出力の削除または設定化** — `src/main.py` の `_setup_logging()` にある frozen バンドル向けファイルログ出力（`platformdirs.user_log_dir`）は dmg デバッグ目的で追加したもの。Settings に「デバッグログを保存する」チェック（デフォルトOFF）を追加するか削除する。該当箇所: `src/main.py` 63〜75行目
4. ~~**Autotrack/Record メニューの実装**~~ **→ v0.1.0 以降で完了**（AutotrackRecordDialog・Autotrack Timer・AOS/LOS 自動接続・録音自動制御）
1e. ~~**Tuneボタンがバンド中心ではなく`downlink_low`（下限）に固定されている疑い**~~ **→ 2026-08-13 実装完了** — `_refresh_radio_control()`の生SQLに`downlink_high`・`uplink_high`を追加。原因は列の見落としで確定していた（`_current_transmitter`にキー自体が存在せず`_on_tune_requested()`が常にバンド下限側へフォールバックしていた）

1f. **Icom サットモード機（IC-9100/9700 等）で、トーンなしのトランスポンダーの CTCSS OFF が送信側 VFO に届かない問題（延期・実機待ち、2026-10-06 追加）** —
    FT-991(A) で、ARICA-2（GMSK、トーンなし）を選ぶと PTT 時に無線機に `ENC` が出る不具合が見つかり、`CT00;` を
    VFO-A（受信側）にしか送っておらず、スプリットの送信側 VFO-B に残った CTCSS ENC が原因と確定して修正した
    （[docs/rig-specific-notes.md](rig-specific-notes.md)「CTCSS OFF は VFO-B（送信側）にも送る」）。同じ種類の欠陥が他機種の経路に
    2 か所残っているが、**対象機が手元になく実機で確認できないため修正を延期した**:
    (1) `HamlibDirectController._apply_mode_and_ctcss_hamlib()` の**同一バンド（V/V・U/U）分岐**は
    「アップリンクにトーン不要」として CTCSS の処理を**丸ごとスキップ**する（`no-CTCSS`）ため、以前に別の衛星で設定した
    トーンが送信 VFO に残る（IC-9100/9700 で U/U の ARICA-2 など）。トーンなしの場合は VFO-B と VFO-A に TONE OFF を送るべき。
    (2) `HamlibDirectController.set_ctcss_tone()` の**接続中の非サットモード経路**は `RIG_VFO_CURR`（通常は受信側）にだけ
    OFF を送る。トランスポンダー選択時は先に切断して VFO-B→VFO-A の順に送る別経路を通るので影響は小さい（手動の CTCSS 送信時のみ）。
    他の経路（FTX-1F・汎用 NET・汎用 Direct 未接続・Icom サットモード別バンド）は送信側にも OFF が届くことをコードで確認済み。
    **着手の条件: サットモード機（IC-9100/9700 等）を使うユーザーが判明した、または実機を借りられたとき**
    （Claude はユーザーがサットモード機の使用を口にした時点でこの項目を思い出して知らせる。メモリ参照）

1g. **gr-satellites の複数ボーレート定義を実録音で絞る（実録音待ち、2026-11-29 追加）** —
    UmKA-1 は gr-satellites 本体の定義が 8 エントリ（1k2/2k4/4k8/9k6 × USP/G3RUH）で、Fast 解析が 118 秒かかっていた
    （9600 USP のみにすると 37 秒、同じ 6 フレーム）。そこで `src/data/gr_satellites_override/UmKA-1.yml` で本体の定義を
    置き換えた（本体と同じ NORAD ID の定義を上書きするフォルダ。`gr_satellites_extra/` は逆で本体を優先する）。
    同じ構造（1200/2400/4800/9600 の 4 エントリ・USP）の下表 7 衛星も同様に遅い可能性が高いが、**実運用のボーレートは
    SatNOGS DB の送信機情報と一致しないことがある（UmKA-1 は 9600 だったが、下表の多くは SatNOGS 上 4800/2400）ため、
    実録音で復号できたボーレートを確認してから**、その 1 エントリだけの上書き定義を作ること。推測で絞らない。
    手順: ①録音（GPD 上で `gr_satellites <NORAD> --wavfile … --iq` の所要時間と復号フレームを計測。Mac にはコピーしない）
    ②復号できたエントリだけを残した `gr_satellites_override/<名前>.yml` を作る ③`tests/test_gr_satellites_backend.py` に
    UmKA-1 と同様の検証を追加 ④この表の「状態」を更新。UTMN-2 は satyaml の周波数（435.485 MHz）と SatNOGS DB
    （435.680 / 436.125 MHz）が異なるので、録音時に実周波数も確認する。

    | 衛星 | NORAD | satyaml の周波数 | SatNOGS DB の downlink（ボーレート） | 状態 |
    |---|---|---|---|---|
    | CUBESX-HSE-3 | 57178 | 436.570 MHz | 4800 | 録音待ち |
    | KUZGTU-1 | 57217 | 437.100 MHz | 4800 | 録音待ち |
    | MONITOR-3 | 57180 | 435.290 MHz | 4800 / 9600（ほか SSTV） | 録音待ち |
    | MONITOR-4 | 57182 | 436.080 MHz | 2400 / 4800 / 9600（ほか SSTV） | 録音待ち |
    | SVYATOBOR-1 | 57187 | 437.875 MHz | 2400 / 4800 | 録音待ち |
    | UTMN-2 | 57203 | 435.485 MHz | 2400 / 4800（436.125）、9600（435.680） | 録音待ち |
    | VIZARD-METEO | 57189 | 437.825 MHz | 2400（ほか SSTV） | 録音待ち |

    エントリが 2 つ以下の `alive` 衛星（BEESAT-1・ESEO・UWE-3・NANOFF-A/B・UND ROADS 1/2 ほか）は短縮の効果が小さいので対象外。
    他に 3〜6 エントリの `alive` 衛星（AISTECHSAT-2・GREENCUBE・TRISAT-R・CATSAT・CELESTA・MTCUBE-2・NUSHSAT-1・LilacSat-2・
    Astrocast 0.1）も同じ手順で後日確認できる。

### モバイル・Web UI
5. **スマホ・タブレット画面の継続確認** — Android 実機でのコンパス連動確認、各種ブラウザでの表示確認

### SDR・デジタルモード
6. ~~**SDR機能の追加（フェーズ1: 初期実装）**~~ **→ v0.1.0 で完了**
7. ~~**APRS 受信・送信・位置ビーコン実装**~~ **→ feature/communications（v0.2.0）で完了**（APRSEngine・Direwolf統合・Bell 202 AFSK復調・PTT CAT制御・Doppler凍結・地図ピン表示）。**AX.25 9600bps G3RUH対応は2026-07-10で追加完了**（Rig+サウンドカード・SDR単体経由の両方、Auto/1200/9600プルダウン。詳細は「AX.25 9600bps G3RUH 対応」セクション参照。フィルタチューニングは1bで実衛星パス待ち）
7c. **APRS 受信ログ 平文/生パケット表示の続き（2026-09-08 実装、後続あり）** — 右クリック Google Map・「Show: 平文/生」トグル・`humanize.py`（aprslib）・最寄り都市（同梱 GeoNames）は実装済み。**v2「両方」表示モード・Telemetry タブへの横展開・humanize カバレッジ拡張・右クリック「aprs.fi で開く」追加**などの計画は [docs/aprs-plain-view.md](aprs-plain-view.md) §5 参照
8. ~~**Telemetry タブ実装**~~ **→ feature/communications（v0.2.0）で完了**（AX.25受信・JSON定義デコード・12衛星フォーマット定義）
8b. ~~**Telemetry タブ gr-satellites 統合**~~ **→ 2026-06-30 で完了**（gr-satellites サブプロセス・UDP IQ 転送・330機以上対応・衛星コンボ・SDR 自動接続・トランスポンダー自動選択・メインリスト連動）
9. **テレメトリーフォーマット定義の追加・検証** — 実際に受信したパケットでオフセット・スケールの検証。未定義衛星のフォーマット調査
9b. ~~**SatNOGS DB テレメトリー投稿 Phase 2（gr-satellites 経路）**~~ **→ 2026-09-04 で完了**（`--kiss_server` サイドチャネル + `_KissFrameReader` + `_on_gr_raw_frame` 配線・gr モードでの SatNOGS ボタン非表示 revert。詳細は「SatNOGS DB へのテレメトリー自動アップロード」セクション参照。**実信号での完全 E2E（録音 IQ + 実 gr_satellites）のみ手動検証待ち**）。あわせて任意項目として `telemetry_log.satnogs_submitted` 列（投稿ステータス記録）も同セクション末尾に記載（引き続き未着手）
10. ~~**CI: Direwolf バンドルビルド**~~ **→ feature/communications で完了**（Linux/Windows/macOS 3ジョブ、タグ push 時に direwolf-{platform}-{arch}.{tar.gz|zip} を Releases にアップロード）
11. ~~**FT4 タブ実装**~~ **→ feature/communications（v0.2.0）で完了**（Ft4Codec/ctypes + ft8_lib・Ft4Scheduler・Ft4QsoManager・Ft4Tab UI・ADIF エクスポート。ft8_lib CI バンドルビルドは v0.2.0 タグ時に Direwolf と同時実施）
11c. ~~**Q65 Phase 1（RX）実装**~~ **→ 2026-06-26 で完了**（Q65Codec/libq65 ctypes・build-q65lib.yml CI・Help > Q65 Library Installation ダイアログ）
11d. ~~**Q65 Phase 2（TX/QSO）実装**~~ **→ 2026-06-26 で完了**（純 Python encoder.py: GF(64)・CRC-12・65-FSK / Q65QsoManager: QSOステートマシン・q65_log DB・ADIF / q65_tab.py: TX UI・TX Enable・Halt TX・Log QSO・Export ADIF）
11e. ~~**METEOR / HRPT 受信タブ実装**~~ **→ 2026-06-29 で完了**（SatDump サブプロセス管理・8衛星対応・Autotrack AOS/LOS 連携・SDR Connect・浮動ログウィンドウ・衛星検索ダイアログ）
11h. ~~**METEORタブにウォーターフォール表示ボタンを追加**~~ **→ 2026-08-20 で完了・実機確認済み**（受信画像プレビュー欄をImage/Waterfallの2タブに分割。`satdump live`に`--fft_enable --fft_size N --fft_rate N --http_server 127.0.0.1:PORT`を追加しSatDump自身のHTTP API `fft_values`をポーリング。実機（METEOR-M N2-3、最大仰角約50°）でStart時のWaterfall自動表示・完了時のImage自動表示・電波受信の視覚的確認とも動作確認済み。詳細は「METEORタブのライブWaterfall表示」セクション参照）
11i. **Q65 タブの SDR 受信対応（急ぎではない、2026-09-19 追加）** — FT4 タブと同じ欠陥が Q65 タブにもあり、
    **SDR 入力（入力コンボの "SDR"）では一度もデコードできない**（Q65 も libq65 が12 kHz音声を要求
    〔`SAMPLE_RATE=12000`〕するのに、`q65_tab.py` の `_on_audio_chunk()` が SDR パイプラインの
    `audio_ready`〔公称48 kHz・実際はさらにずれている・USB復調は周波数を1350 Hz下へずらす〕をそのまま
    受信バッファへ入れている）。FT4 は 2026-09-19 に修正済み（[communications.md](communications.md) の
    「SDR 経由の FT4 受信」、`src/sdr/usb_audio.py` の `SdrUsbAudioTap`／`UsbAudio12k`）なので、
    **同じ処理を流用して直す**: `q65_tab.py` の `_connect_sdr_audio()` 相当（`pipeline.audio_ready.connect()`
    ＋`request_audio()`、524〜551行付近）を、FT4 タブ（`ft4_tab.py` の `_connect_sdr_audio()` /
    `_disconnect_sdr_audio()`）と同様に「`SdrUsbAudioTap` を作って `pipeline.subscribe()`、切断時に
    `unsubscribe()`＋`stop()`」へ置き換える。Q65 は周期が15〜60秒と長く、周波数の許容差・弱信号
    （ムーンバウンス等）向けなので、`UsbAudio12k` の通過帯域（0〜約3.5 kHz）とAGC（時定数4秒）が
    十分かも確認すること。検証は FT4 同様、`Q65Codec`/`encoder.py` で合成した送信をSDRのI/Q
    （解析信号）にして通し、`Q65Codec` のデコードが成功することを確認する（`tests/test_usb_audio.py`
    の FT4 通しテストが雛形）。関連: SDR Control の USB/LSB 復調が音の周波数を保たない件
    （[sdr.md](sdr.md) の Demodulator 節・[communications.md](communications.md) の FT4 節）は
    は 2026-09-19 に修正済み（[sdr.md](sdr.md)）。FT4/Q65 は12 kHz要求などのため専用経路のまま
11j. **I/Q 直流除去フィルタの見直し（要検討、実信号での判断待ち、2026-09-19 追加）** — SDR の
    復調系（`sdr/demodulator.py` の `_remove_dc()`、`comms/aprs/g3ruh_demod.py`・
    `afsk_audio_demod.py` の `G3ruhDiscriminator`）は、RTL-SDR 等の**中心（0 Hz）に出るLO由来の
    直流スパイク**を消すため、入力直後に I/Q それぞれへ **30 Hz の1次ハイパス**をかけている。
    この副作用として、**中心にちょうど同調した狭帯域FM信号の搬送波成分（0 Hz付近）も一部削られる**。
    合成した1200bps Bell 202信号（偏移±3 kHz）で、ハイパスを約0.4 Hzまで弱めるとDirewolfの復号数が
    SNR 10 dBで18→27/30、9 dBで4→12/30（約1 dB相当）に改善した。9600bpsはほぼ変化なし
    （SNR 11 dBで21→22/30）。**未確認/判断できないこと**: 実SDRの直流スパイクが復号を妨げる度合い
    （弱めるとスパイクが残る）とのトレードオフで、実信号なしでは決められない。実信号での検証
    （RTL-SDR で録音した実IQを、ハイパスの折り返し周波数を変えて Direwolf にオフライン投入し、
    復号数を比較する）を経て決める。選択肢: (a) 折り返しを下げる（例: 5 Hz）、(b) 遅い平均で
    真の定数DCだけを推定して引く、(c) 現状維持（運用で Offset を数 kHz ずらして中心を避ける）。
    測定の詳細は [communications.md](communications.md) の「1200bps（Bell 202 AFSK）も同日中に
    同じ手当てをした」節末尾の「未着手の観察」参照
11f. ~~**CW Decoder タブ実装**~~ **→ 2026-06-30 で完了（v0.2.6）**（deepcw-engine ONNX / onnxruntime 自動 pip インストール / model.onnx 自動ダウンロード / CW-R トランスポンダー自動オープン）
11g. **MARMOTSat DVB-S2 受信タブ実装（保留中、2026-07-24）** — MARMOTSat の HF DVB-S2
    画像ビーコン（29.410 MHz）受信。一次情報（flowgraph／実 IQ／パイロット設定）が
    入手できず保留。**詳細・再開トリガー・監視先は [docs/marmotsat.md](marmotsat.md) の
    §3 に移設した**（2026-09-06。GNU Radio flowgraph リポジトリが `gitlab.orcasat.ca`
    から `gitlab.uvic-cfar.com` へ移転し到達可能になっている点を含む）。同ファイル §2 に
    AX100 VHF デジピーターの CSP ヘッダー未確定問題もまとめてある。
11b. **SDR フェーズ2（将来）— アマチュア衛星・デジタルモード** — HRPT/LRPT は 11e で完了、gr-satellites は 8b で完了、AI-CW は 11f で完了
12. **SDR フェーズ2（将来）— 業務用衛星受信** — Inmarsat-C (STD-C)・Cospas-Sarsat L帯・Iridium L帯 ACARS・Orbcomm・みちびき（QZSS）データ放送（詳細は「業務用衛星受信」セクション参照）
13. ~~**SDR Device Installation ダイアログ**~~ **→ v0.1.0 で実装済み**（src/ui/sdr_install_dialog.py — USB VID/PID スキャン・apt/brew/Zadig 誘導）
14. ~~**Help > gr-satellites… ダイアログ**~~ **→ feature/communications で完了**（src/ui/gr_satellites_dialog.py — 検出ステータス・バンドルのDownload & Install・conda-forge/PPA/ソースビルド案内。2026-07-31にpip案内の誤りとmacOS向けバンドル配布を追加、詳細は「gr-satellitesのバンドル配布」セクション参照）
15. ~~**SSTV / SSDV 受信タブ**~~ **→ feature/communications で完了**（SstvDecoder・SsdvDecoder・SstvTab・SDR audio_ready 接続・AX.25 raw_frame_received タップ）

### データ・連携
16. **観測ログ機能** — 実際に追尾・通信した衛星パスを記録・集計・エクスポートする機能
16b. **テレメトリーのダッシュボード表示（いずれ・急がない、2026-12-13 追加）** — SatNOGS の Grafana
    ダッシュボードのような見やすく美しい表示を、今のグラフだけの「Graph」サブタブに加えて持ちたい
    （ユーザー要望）。Grafana は組み込まず、FBSAT59 内（Qt）で作る。案:
    - 現在値の大きな表示（電池電圧・温度など。正常範囲を色で示す）
    - 電圧・充電量などのゲージ
    - 同じ単位の項目（各面の温度など）を 1 枚に重ねた凡例付きグラフ（現行は 1 項目 = 1 グラフ）
    - 機器の ON/OFF・モードの色付きランプ
    - 「電源」「温度」「姿勢」などの区画に分けた一画面構成
    画面構成は衛星ごとの定義ファイル（`telemetry_formats` と同じ考え方）で持ち、定義の無い衛星は
    現行のグラフ表示のままにする。まず実受信データのある OrigamiSat-2（68795）1 機で試す。
    現行の実装は [telemetry.md](telemetry.md) の「Graph」サブタブ節を参照。
    なお SatNOGS 側の Grafana ダッシュボードはデコーダー公開だけでは作られず、編集権限を得て手作業で
    作るもの。FBSAT59 側の表示とは切り離して扱う。
17. ~~**多言語対応（日本語）フェーズ2 — メニュー・Help画面・主要タブ/ダイアログ**~~ **→ 2026-07-08 で完了**（View > Language > Japanese 実装済み。詳細は「多言語化ロードマップ」セクション参照。Web UI・タブ内部の一部は引き続き未着手）

### ハードウェア連携
18. **追加リグの実機テスト** — TS-2000・FT-817ND 等でのドップラー制御動作確認（IC-9100・IC-9700 は v0.1.27 で確認済み）
19. **WSJT-X / JS8Call 連携** — デジタルモード運用ソフトとの周波数・モード連動（将来）
20. **FT4: 送信エンコードの ft4wsjt 化・ft4wsjt の同梱（検討中、2026-10-18）** — 当面は現状維持
    （受信は ft4wsjt がオプションで、無ければ ft8_lib の軽量デコーダー。送信エンコードは ft8_lib の
    `ftx_message_encode()`/`ft4_encode()` ＋自前の `symbols_to_audio()`）。様子を見て、送信側も
    WSJT-X と完全に同一にした方がよいと判断した時点で変更する可能性がある。判断材料:
    - **サイズ**: 配布物は ft4wsjt が約 110〜770 KB、ft8_lib が約 24〜140 KB（圧縮後）で、同梱しても
      インストーラーの大きさはほぼ変わらない（Windows は FFTW3 の DLL 分が増える）。
    - **ft8_lib は外せない**: 現状の送信エンコードは ft8_lib に依存するため、ft4wsjt の同梱は
      置き換えではなく追加になる。送信側も ft4wsjt に移すなら、エンコード API を `libft4wsjt` の
      ブリッジ（`scripts/wsjtx_bridge/ft4wsjt_bridge.f90`）に追加し、送信波形をもう一度検証する必要がある。
    - **送信性能への期待は小さい**: トーン列は規格で決まるため WSJT-X と同じ結果になるはずで、
      波形は 2026-10-05 に `gen_ft4wave` と最大誤差 0.002 で一致、本家 jt9 でもデコードできることを確認済み。
      改善が見込めるのは、エンコードそのものではなく運用条件（RF の回り込み・TX レベル・ドップラー残差）の側。
    - **既定デコーダーの負荷**: 拡張デコーダーはデコードが重く（デスクトップで約 0.4 秒、低スペック PC では数倍）、
      既定にすると遅い PC で周期の取りこぼしが増える可能性がある。
    - **ライセンス（確認済み 2026-10-18）**: WSJT-X は GPL-3.0（`COPYING`。Fortran ソースに個別の
      「or later」表記は無い）、ft8_lib は MIT。FBSAT59 は GPL-2.0-or-later なので GPL-3.0 の部品と組み合わせて
      配布できる。同梱する場合は README/About に WSJT-X のソースの入手先とバージョンを明記する。

---
