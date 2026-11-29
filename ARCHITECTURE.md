# ARCHITECTURE.md — pc-mcp の構成

[README.md](README.md) の補足。導入を AI に任せる場合は [FOR_AI.md](FOR_AI.md) を参照。

## 全体像

```mermaid
flowchart LR
    C["MCP クライアント<br/>(Gemini / Claude 等)"] -->|HTTPS| F["公開層<br/>Tailscale Funnel<br/>または認証つきリバースプロキシ"]
    F -->|127.0.0.1:18766| S["pc-mcp (server.py)<br/>FastMCP + OAuth 2.1"]
    S --> T["ツール実行<br/>シェル / ファイル / 画面入力"]
    S --> K["ホスト上の秘密ファイル<br/>secret.key / login.hash"]
```

- サーバ本体は単一ファイル `server.py`（FastMCP）。`127.0.0.1:18766` にのみ bind する
- 常駐は systemd ユーザサービス `pc-mcp`（`deploy-on-host.sh` が生成）
- 公開層は Tailscale Funnel を想定。リバースプロキシ配下に置く場合は `PCMCP_ROOT_PATH` で root path を合わせる

## 認証フロー

```mermaid
sequenceDiagram
    participant C as MCPクライアント
    participant S as pc-mcp
    participant O as オーナー(ブラウザ)
    C->>S: GET /.well-known/oauth-protected-resource
    S-->>C: 認可サーバのメタデータ
    C->>S: POST /register (動的クライアント登録)
    S-->>C: client_id / client_secret
    C->>O: /authorize へ誘導 (PKCE S256)
    O->>S: GET /authorize
    alt セッション Cookie なし
        S-->>O: 302 /login
        O->>S: POST /login (パスワード)
        Note over S: argon2 ハッシュで検証し<br/>HMAC 署名 Cookie (24h) を発行
    end
    S-->>C: 認可コード (redirect)
    C->>S: POST /token (コード + PKCE verifier, Basic 認証)
    S-->>C: アクセストークン
    C->>S: POST /mcp (Bearer トークン)
```

構成要素：

- **OAuth プロバイダ**：FastMCP の `InMemoryOAuthProvider`。認可コード + PKCE、DCR（動的クライアント登録）有効。クライアントとトークンはメモリ内保持のため、再起動すると再認可が必要
- **ログインゲート**：`LoginGateMiddleware` が `GET /authorize` を横取りし、セッション Cookie がなければ `/login` へ飛ばす。パスワードは `login.hash`（argon2）で検証。Cookie は `secret.key` による HMAC 署名つきで、有効期間24時間
- **トークンエンドポイント互換シム**：`TokenClientIdMiddleware`。RFC 6749 では `client_id` を Basic 認証ヘッダだけに載せるのが正規だが、MCP Python SDK のクライアントはフォームボディにも `client_id` を要求する。Basic 側にだけある場合に識別子だけをボディへ複写して両対応にしている（認証自体は下流が通常どおり検証）

## エンドポイント

| パス | 役割 |
|---|---|
| `/mcp` | MCP 本体（Streamable HTTP） |
| `/.well-known/oauth-protected-resource` | RFC 9728 メタデータ |
| `/.well-known/oauth-authorization-server` | 認可サーバメタデータ |
| `/register` | 動的クライアント登録 |
| `/authorize` | 認可エンドポイント（ログインゲート対象） |
| `/token` | トークンエンドポイント |
| `/login` | オーナーのパスワードログイン |

## ポート root の原則（重要）

RFC 9728 準拠のクライアント（Gemini 等）は、リソースサーバのメタデータを **オリジン（ポート）の root** から組み立てて探索します。たとえばエンドポイントが `https://host:8443/pc-mcp/mcp` でも、探索は `https://host:8443/.well-known/...` を見に行きます。

そのため、同じポートの root に別の MCP サーバがいると、クライアントは**サブパス側ではなく root 側のサーバを黙って登録**します（実際に踏んだ問題です）。対策は次のどちらか：

1. そのサーバ専用のポートで Funnel 公開し、root に置く
2. ゲートウェイ（nginx 等）の root パスに `/mcp`、`/authorize`、`/token`、`/register`、`/.well-known/` を割り当てて載せ替える

登録後は必ず、クライアント側に表示されるサーバ名とツール一覧が意図したものか確認してください。

## ホスト上のファイル

`~/pc-mcp/` 配下（deploy スクリプトが用意）：

| ファイル | 内容 | Git |
|---|---|---|
| `server.py` | サーバ本体 | 対象 |
| `.venv/` | Python 仮想環境 | 除外 |
| `secret.key` | セッション Cookie の HMAC 鍵 | **除外（秘密）** |
| `login.hash` | ログインパスワードの argon2 ハッシュ | **除外** |
| `login-password.txt` | パスワード平文（オーナーが見るためだけに保持、chmod 600） | **除外（秘密）** |

systemd ユニットは `~/.config/systemd/user/pc-mcp.service`。環境変数 `PCMCP_BASE_URL`（公開 URL）、`PCMCP_HOST`、`PCMCP_PORT`、`PCMCP_NAME`、`PCMCP_ROOT_PATH` と、デスクトップセッション用の `DISPLAY` / `WAYLAND_DISPLAY` / `DBUS_SESSION_BUS_ADDRESS` / `XDG_RUNTIME_DIR` を渡している（スクリーンショットと入力系ツール用）。

## セキュリティモデル

- 前提：**「認可を通ったクライアント = オーナーの完全な PC 操作権」**。ツールは意図的に強い（フルシェル）。守りは認可フローの一点に集約されている
- パスワードを知らない者は `/authorize` の手前で止まり、クライアント登録を完了できない
- トークンは短命ではないがメモリ内のみ。再起動で全失効する（意図せぬ永続化を避ける副作用として割り切っている）
- 公開層は Funnel / プロキシ側の TLS 前提。サーバ単体を平文で晒さないこと
