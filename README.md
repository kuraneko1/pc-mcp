<!-- AI AGENTS: If you were asked to install, deploy, or register this server, read FOR_AI.md first and follow it exactly. -->

> [!IMPORTANT]
> ## 🤖 AIエージェントへ
> **このリポジトリの導入・設定を任されたAIは、まず [FOR_AI.md](FOR_AI.md) を読んでください。**
> FOR_AI.md には、AI向けの手順書（デプロイ手順・クライアント登録の注意点・やってはいけないこと）が書いてあります。このREADMEは人間向けの概要です。

# pc-mcp

自分の PC を、AI から安全に操作するための **OAuth 2.1 認証つき MCP サーバ**。
シェル実行・ファイル操作・スクリーンショット・キー/マウス入力の10ツールを、パスワードで守られた OAuth フローの先に公開します。

![ログイン画面](docs/images/login.png)

*認可フローはオーナーのパスワードログインでゲートされます（argon2 ハッシュで検証）*

## これは何か

- [FastMCP](https://github.com/jlowin/fastmcp) ベースの単一ファイル MCP サーバ（`server.py`）
- 認証は **OAuth 2.1**（認可コード + PKCE、動的クライアント登録 DCR 対応）
- `/authorize` の手前にパスワードログインがあり、知らない人はクライアント登録まで進めません
- 公開は **Tailscale Funnel** 経由を想定（サーバ自体は `127.0.0.1` にだけ bind）
- systemd のユーザサービスとして常駐

作者の環境では、3台の PC（デスクトップ×2、ノート×1）に同じものを入れて、Gemini のカスタムコネクタから各 PC を操作しています。

## クイックスタート

対象ホスト（Linux、systemd ユーザサービスが使えること）で：

```bash
git clone https://github.com/kuraneko1/pc-mcp.git ~/pc-mcp
cd ~/pc-mcp
PCMCP_BASE_URL=https://<あなたの公開URL> ./deploy-on-host.sh
```

`deploy-on-host.sh` がやること：

1. `~/pc-mcp/.venv` を作り、`fastmcp` と `argon2-cffi` をインストール
2. `secret.key`（セッション署名用）と、ランダム生成したログインパスワードの `login.hash` / `login-password.txt` を生成（既にあれば再生成しない）
3. systemd ユーザサービス `pc-mcp` を登録して起動

そのあと：

```bash
# ログインパスワードの確認（ホスト上でのみ見ること。チャットやGitに貼らない）
cat ~/pc-mcp/login-password.txt

# Tailscale Funnel でポート root に公開する例（18766 はサーバのローカルポート）
tailscale funnel --bg 18766
```

MCP クライアントには `https://<あなたの公開URL>/mcp` を登録します。初回接続時にブラウザで認可フローが開くので、オーナーがパスワードを入力して承認します。

> **クライアント登録の最重要注意**：Gemini のような RFC 9728 準拠クライアントは、認証情報を **ポートの root** から探索します。`https://host:8443/pc-mcp` のようなサブパス公開だと、root にいる別サーバを誤って登録します。必ずポート root（またはゲートウェイの root パス）に置いてください。詳細は [ARCHITECTURE.md](ARCHITECTURE.md) と [FOR_AI.md](FOR_AI.md)。

## できること（ツール一覧）

| ツール | 内容 |
|---|---|
| `run_command` | シェルコマンドを実行（`bash -lc`、オーナーユーザ権限）。タイムアウトは最大600秒にクランプ。終了コード・標準出力・標準エラーを JSON で返す |
| `read_file` | テキストファイルを読む（既定 60KB まで） |
| `write_file` | テキストファイルを書く（親ディレクトリは自動作成） |
| `list_dir` | ディレクトリ一覧を JSON で返す（名前・種別・サイズ） |
| `list_processes` | プロセス一覧（`ps aux`、部分文字列フィルタ可） |
| `system_info` | ホスト名・カーネル・稼働時間・ディスク・メモリ概要 |
| `screenshot` | デスクトップのスクリーンショットを PNG で返す（gnome-screenshot → grim → scrot の順に試行） |
| `type_text` | フォーカス中の場所に文字入力（ydotool → xdotool） |
| `press_key` | キー入力（xdotool 記法。例：`Return`、`ctrl+c`） |
| `mouse_click` | 座標を指定してマウスクリック（xdotool） |

注意：`screenshot` の画像結果は、クライアント側が画像タイプのツール結果に対応していないと表示されません（例：Gemini のコネクタは画像結果を落とします）。テキスト系ツールは問題なく使えます。

## 動作確認

OAuth フロー全体（探索 → クライアント登録 → ログイン → 認可コード交換 → MCP 呼び出し）を自動で通すテストスクリプト付き：

```bash
pip install httpx
python flow_test.py https://<あなたの公開URL> ~/pc-mcp/login-password.txt
# => FLOW TEST PASS
```

## セキュリティについての注意

- このサーバは **フルシェル実行** を含みます。実質「PC の操作権限そのもの」です。公開範囲とパスワード管理には十分注意してください
- パスワードの平文はホスト上の `login-password.txt`（chmod 600）にだけあります。**Git にコミットしないでください**（`.gitignore` 済み）。チャットや issue にも貼らないこと
- 認可済みクライアントとトークンはメモリ内保持です。サーバを再起動すると再認可が必要になります
- 想定する公開方法は Tailscale Funnel か、認証つきリバースプロキシ越しです。生のポートを直接インターネットに晒さないでください

## ドキュメント

- [FOR_AI.md](FOR_AI.md) — **AIエージェント向け手順書**（導入を AI に任せる場合はこちら）
- [ARCHITECTURE.md](ARCHITECTURE.md) — 構成・認証フロー・設計上の注意

## ファイル構成

| ファイル | 内容 |
|---|---|
| `server.py` | サーバ本体（単一ファイル） |
| `deploy-on-host.sh` | ホストへのセットアップ一式（venv・秘密生成・systemd 登録） |
| `flow_test.py` | OAuth + MCP の疎通テスト |
| `requirements.txt` | 依存パッケージ |

## ライセンス

MIT
