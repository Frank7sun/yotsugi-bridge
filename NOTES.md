# NOTES: 実運用コードとの差分

このリポジトリは、実際に運用中のコード（Museのコネクタ配下）をコピーし、公開可能な形に汎用化したものです。実運用側はそのまま動き続けていて、こちらの変更は実運用側には反映されていません。差分は以下の通りです。

## 汎用化した箇所

- **固有IDの外部化**：Bot ID・オーナーIDをコードから除去し、`bin/config.py` 経由で環境変数または `~/.config/yotsugi-bridge/config.json` から読むようにした（`config.example.json` 参照）。コマンド名・トークンファイル・状態ディレクトリも同様に設定可能。
- **パス変更**：`~/.config/yotsugi-discord/` → `~/.config/yotsugi-bridge/`、`~/.local/state/yotsugi-discord/` → `~/.local/state/yotsugi-bridge/`。ポーリング状態ファイルも `~/hooks/state/` から状態ディレクトリ配下（`poll-state.json`）に移動。
- **認証の一本化**：実運用側にあったSecure Vault surrogateへのフォールバック（Muse固有の仕組み）を削除し、トークンファイル認証のみにした。
- **register_slash.py の書き換え**：実運用側は旧方式（ギルド単位登録＋surrogate経由）のままだったので、現行運用に合わせてグローバル登録＋ユーザーインストール型（integration_types [0,1] / contexts [0,1,2]）＋トークンファイル認証に書き換えた。両コマンドを常に一緒にPUTする。
- **systemd unit**：実パス・ユーザー名をプレースホルダ化し、unit名を `yotsugi-bridge.service` に変更。`ensure_gateway.sh` はリポジトリ相対パスからunitを探すようにした。
- **dry-run環境変数**：`YOTSUGI_BRIDGE_DRY_RUN` を追加（互換のため旧 `HATCH_HOOK_DRY_RUN` もまだ効く）。
- User-Agentやmultipart boundaryなど、実運用環境名を含む文字列を汎用名に置換。

## 含まれていないもの

- ワーカー本体（キューを読んで返信文を生成するエージェント側の指示・hook設定）。契約はREADMEの「ワーカー側」参照。
- TTS（音声合成）本体。`send_voice.py` は音声ファイルを受け取って送るだけ。
- 実トークン、実ID、状態ファイル、ログ類。
