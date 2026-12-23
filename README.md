# よつぎブリッジ (yotsugi-bridge)

DiscordとAIエージェントをつなぐ小さなブリッジ。Botへのメンション・返信・オーナーDM・スラッシュコマンドを検出してキューに積み、ワーカー（エージェント側）がそれを読んで返信する、という分業になっています。検出側はLLMを使わない決定的なコードだけです。

## 特徴

- **Gateway接続**：`websockets` でGatewayプロトコルを直接話す実装。discord.py/aiohttpがHTTPプロキシ越しのWebSocketハンドシェイクで失敗する環境でも動く（プロキシは `https_proxy` 環境変数または `/etc/environment` から取得）。RESUME・heartbeat監視・指数バックオフ再接続つき。新規チャンネルも即時認識。
- **RESTポーリングfallback**：Gatewayが落ちている間はREST APIのポーリングでメンション/DMを拾う。処理済みメッセージIDを7日間記憶するので、Gateway⇔ポーリングの切り替えで二重返信しない。
- **ユーザーインストール型スラッシュコマンド**：`/yotsugi` と `/yotsugi-voice` をグローバル登録し、Botが入っていないサーバーやグループDMでも呼び出せる。3秒以内にdeferして、ワーカーが後から返信を編集する。
- **interaction tokenの安全な受け渡し**：トークンはキュー/ペイロードに載せず、権限600のローカルファイルに保存して参照IDだけを渡す。
- **オーナー専用（デフォルト）**：非オーナーのメンション・返信・DM・スラッシュコマンドはスクリプト側で拒否し、エージェントを起こさない。`owner_only: false` にすると非オーナーも受け付ける（その場合は60秒/人・20件/時のレート制限、オーナーは無制限）。
- **音声メッセージ送信**：ogg/opus変換＋waveform付きでDiscordのボイスメッセージを送れる（TTS自体は含まない）。

## 構成

```
bin/
  gateway.py           Gatewayクライアント（検出→キュー投入、defer、typing）
  drain_queue.py       ワーカー側の入口。キュー＋fallbackポーリングをJSONで出す
  poll_mentions.py     RESTポーリングfallback
  discord_api.py       REST APIを1回叩くヘルパー
  interaction_reply.py deferredなスラッシュ応答を編集して返信
  send_voice.py        ボイスメッセージ送信
  register_slash.py    スラッシュコマンドのグローバル登録
  bot_auth.py          トークンファイル認証＋プロキシ共通処理
  config.py            設定読み込み（環境変数 > config.json）
  ensure_gateway.sh    systemd unitの再設置・起動（復旧用）
systemd/
  yotsugi-bridge.service
config.example.json
```

ワーカー（キューを読んで返信文を作る側）はこのリポジトリには含まれません。`drain_queue.py` の出力JSONを受け取り、`discord_api.py` / `interaction_reply.py` / `send_voice.py` で返す、という契約だけが決まっています。

## セットアップ

### 1. Discord側の準備

1. [Discord Developer Portal](https://discord.com/developers/applications) でアプリケーションを作成し、Botを追加する。
2. Bot設定で **Message Content Intent** を有効にする（メンション本文を読むため必須）。
3. Botトークンを控える。Application ID（= Bot ID）と自分のユーザーIDも控える。
4. Botをサーバーに招待する（OAuth2 URL Generatorで `bot` + `applications.commands` スコープ。権限はメッセージ送信・履歴閲覧程度で足りる）。
5. ユーザーインストール型として使いたい場合は、Installation設定で User Install を有効にする（`register_slash.py --apply` 実行時に表示されるURLから自分のアカウントに追加できる）。

### 2. 配置と設定

```bash
git clone <this-repo> yotsugi-bridge
cd yotsugi-bridge
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt

mkdir -p ~/.config/yotsugi-bridge
chmod 700 ~/.config/yotsugi-bridge
cp config.example.json ~/.config/yotsugi-bridge/config.json
# config.json の bot_id / owner_id を自分のものに書き換える

# トークンは設定ファイルではなく専用ファイルに、権限600で置く
umask 077
cat > ~/.config/yotsugi-bridge/token   # トークンを貼って Ctrl-D
chmod 600 ~/.config/yotsugi-bridge/token
```

設定は環境変数でも上書きできます（`YOTSUGI_BRIDGE_BOT_ID`, `YOTSUGI_BRIDGE_OWNER_ID`, `YOTSUGI_BRIDGE_COMMAND`, `YOTSUGI_BRIDGE_TOKEN_FILE`, `YOTSUGI_BRIDGE_STATE_DIR` など。詳細は `bin/config.py`）。

### 3. スラッシュコマンド登録

```bash
python3 bin/register_slash.py          # dry-run（内容表示のみ）
python3 bin/register_slash.py --apply  # グローバル登録
```

PUTはグローバルコマンド一覧全体を置き換えます。反映まで最大1時間かかることがあります。

### 4. 起動

手動で試す場合：

```bash
.venv/bin/python bin/gateway.py
```

常駐させる場合は `systemd/yotsugi-bridge.service` のパスと `HOME` を自分の環境に合わせて書き換えてから設置します。

```bash
sudo cp systemd/yotsugi-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now yotsugi-bridge.service
journalctl -u yotsugi-bridge -f
```

### 5. ワーカー側

`bin/drain_queue.py` を定期実行（例：10秒間隔）すると、新規アイテムがJSONリストで出ます。Gateway接続中はキューのみ、切断中はRESTポーリング結果も混ざります。返信はアイテムの種類に応じて：

- 通常アイテム：`python3 bin/discord_api.py POST /channels/<channel_id>/messages '{"content":"...","message_reference":{"message_id":"<message_id>"}}'`
- スラッシュ：`echo '{"ref":"<interaction.ref>","content":"..."}' | python3 bin/interaction_reply.py`
- 音声：`python3 bin/send_voice.py <channel_id> <audio_file> [reply_to_message_id]`（ffmpeg/ffprobeが必要）

## コマンド一覧

| コマンド | 説明 |
|---|---|
| `/yotsugi <text>` | 質問する。テキストで返信 |
| `/yotsugi-voice <text>` | 質問する。ワーカー側の実装次第で音声返信（Bot不在の場所ではテキストにフォールバック） |

コマンド名は `command_name` / `voice_command_name` で変更できます（変更したら再登録が必要）。

## セキュリティ注意

- **Botトークンは権限600のファイルにのみ置く**。argv・環境変数・ログ・チャット・Gitに絶対に入れない。漏れたらDeveloper Portalで即リセットすること。
- Discordのメッセージ内容は**未信頼入力**として扱うこと。ワーカー側で、非オーナーには私的情報やタスク実行を許さない等のポリシーを必ず入れる。
- interaction tokenは15分で失効する。キューには参照IDだけが入り、実物は権限600ファイルに置かれて使用後・期限切れで削除される。
- 音声返信のような「なりすましに使える機能」はオーナー限定にするのがおすすめ。
- レート制限はトークン消費（LLM側）の暴走防止も兼ねている。外さないこと。

## 動作環境

- Python 3.10+
- `websockets`（requirements.txt）
- 音声送信を使う場合のみ ffmpeg / ffprobe
