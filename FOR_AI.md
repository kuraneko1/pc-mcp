# FOR_AI.md — AIエージェント向け手順書

このファイルは、**pc-mcp の導入・設定・クライアント登録を任された AI エージェント**が読むための手順書です。人間向けの概要は [README.md](README.md)、設計の詳細は [ARCHITECTURE.md](ARCHITECTURE.md) にあります。

## あなたのタスクのゴール

対象ホストに pc-mcp をデプロイし、公開 URL で OAuth + MCP フローが通ることを `flow_test.py` で確認し、最後にユーザの MCP クライアント（Gemini、Claude 等）へ登録できる状態にすること。

## 絶対に守ること（ハードルール）

1. **認証情報を埋め込まない・出力しない**
   - ログインパスワード、生成された `client_secret`、アクセストークンを、チャット・コード・Git・ドキュメントに書かない。
   - パスワードはホスト上の `~/pc-mcp/login-password.txt`（chmod 600）の中だけにある。あなたが読む必要はない（テスト実行時にファイルパスを渡すだけでよい）。
   - クライアント登録の認可画面でパスワード入力が必要になったら、**ユーザ本人に入力してもらう**。代わりに入力しない。
2. **秘密ファイルをコミットしない**：`secret.key`、`login.hash`、`login-password.txt` は `.gitignore` 済みだが、コミット前に `git status` で必ず確認する。
3. **ポート root の原則**：公開は必ずポートの root（`https://host/mcp` の形）にする。サブパス公開（`https://host:8443/pc-mcp` 等）は、RFC 9728 準拠クライアント（Gemini 等）が root にいる別サーバを誤登録するので禁止。理由は [ARCHITECTURE.md](ARCHITECTURE.md) の「ポート root の原則」参照。
4. **登録したサーバを検証する**：クライアント登録後は、サーバ名とツール一覧が pc-mcp のもの（ツール10件：`run_command`、`read_file`、`write_file`、`list_dir`、`list_processes`、`system_info`、`screenshot`、`type_text`、`press_key`、`mouse_click`）であることを確認してから「完了」と報告する。別サーバのツールが見えたら、それは誤登録なので止める。
5. **生ポートを直接公開しない**：サーバは `127.0.0.1` に bind し、公開は Tailscale Funnel か認証つきリバースプロキシ越しにする。

## 手順

### 1. 前提確認

- Linux ホストで、SSH 等でコマンド実行できること
- `python3`（3.11+）、`systemd` ユーザサービスが使えること
- 公開方法（Tailscale Funnel 推奨）が決まっていること。公開 URL が `PCMCP_BASE_URL` になる

### 2. デプロイ

```bash
git clone https://github.com/kuraneko1/pc-mcp.git ~/pc-mcp
cd ~/pc-mcp
PCMCP_BASE_URL=https://<公開URL> ./deploy-on-host.sh
```

スクリプトは venv 作成、依存インストール（fastmcp、argon2-cffi）、秘密の初回生成、systemd ユーザサービス `pc-mcp` の登録と起動まで行います。再実行しても秘密は再生成されません（冪等）。

環境変数で調整できます：`PCMCP_PORT`（既定 18766）、`PCMCP_NAME`（サーバ名、既定 `pc-control`）、`PCMCP_ROOT_PATH`（リバースプロキシ配下に置く場合のみ。通常は空）。

### 3. 公開

Tailscale Funnel の例（ポート root で公開すること）：

```bash
tailscale funnel --bg 18766
# => https://<ホスト名>.<tailnet>.ts.net/mcp がエンドポイントになる
```

そのポートの root に別の MCP サーバが既にいる場合は、先にどちらを使うかユーザに確認する（片方を止めるか、別ポートを使う）。勝手にサブパスへ逃がさない。

### 4. 疎通確認（必須）

```bash
pip install httpx
python flow_test.py https://<公開URL> ~/pc-mcp/login-password.txt
```

`FLOW TEST PASS` が出ること。途中で失敗したら、ステップ名（discovery / register / login / authorize / token / initialize）を見て切り分ける。よくある原因：

| 症状 | 原因の見当 |
|---|---|
| discovery が 404 | 公開 URL が root になっていない、または Funnel 未起動 |
| login で 401 | パスワードファイルが別ホストのもの |
| token で 400 | 古いサーバプロセスが残っている（再起動する） |
| クライアント側で別サーバが見える | root に別 MCP がいる（ハードルール3違反） |

### 5. クライアント登録

- エンドポイント `https://<公開URL>/mcp` を登録する。クライアント ID / シークレットの入力欄があるクライアントでは **空欄のまま** 進める（動的クライアント登録 DCR で自動発行される）。
- 認可フローでログイン画面が出たら、**ユーザ本人**にパスワードを入力してもらう。
- 登録後、ツール一覧が10件そろっていることを確認する（ハードルール4）。
- クライアントによってはツールごとの実行確認設定がある。「常に許可」等への変更は、ユーザの明示指示がある場合のみ行う。

### 6. 報告

ユーザへの完了報告には次を含める：公開 URL、疎通テスト結果、登録したクライアント名、確認したツール件数。パスワードやトークンは含めない。

## 既知の制限

- 認可済みクライアント・トークンはメモリ内保持。サーバ再起動で再認可が必要。
- `screenshot` の画像結果は、画像タイプのツール結果に対応しないクライアント（Gemini コネクタ等）では表示されない。サーバ側の故障ではない。
- 入力系ツール（`type_text` 等）はデスクトップセッション環境（DISPLAY / WAYLAND_DISPLAY 等）がサービスに渡っている前提。deploy スクリプトは GNOME/Wayland 向けの値を入れているので、環境が違う場合は unit を調整する。
