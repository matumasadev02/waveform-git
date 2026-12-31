# Forgejo 15 LTS を使う

Git LFS を利用し、曲ごとに非公開リポジトリを用意する。Windowsで接続を試す場合は、まずPC内で完結する試験環境を使う。

## Windows PCで再試験する

Docker Desktop の Linux コンテナ、Git for Windows、Git LFS、Python 3.11 以降を使用する。プロジェクトのルートで次のコマンドを実行する。最初の取得だけインターネット接続が必要。

```powershell
$previousHost = $env:WG_HOST
try {
    $env:WG_HOST = "127.0.0.1:3481"
    docker --context desktop-linux compose -f deploy/forgejo/compose.yaml -f deploy/forgejo/compose.local.yaml pull
} finally {
    $env:WG_HOST = $previousHost
}
python -m tests.forgejo_smoke
python -m tests.forgejo_smoke --gcm
```

- [試験スクリプト](../../tests/forgejo_smoke.py)はランダムな名前のテストプロジェクトを起動し、2人の架空のユーザーで [team.py](../../waveform_git/team.py) を使って曲の提出・統合・再取得を試す。試験用の Edit と短い WAV を自動生成する。
- [ローカル専用の設定](compose.local.yaml)で同じPCの `127.0.0.1:3481` だけを公開する。Caddy 内部CAをテストプロセス内で信頼し、OSやGitの共通設定は変更しない。テスト終了時にはその回のコンテナとボリュームを削除する。ポートが使用中なら同時起動を避ける。
- テスト用 API トークンは使い捨て。日常利用するアカウント、VPS、既存曲のリモートを試験先に指定する機能はない。PCアプリの接続手順は[操作ガイド](../../README.md)を参照。

## 既存のCaddyを使うVPSへの配置

[compose.yaml](compose.yaml) は公開用サーバーの設定例。ローカル用のCaddyとポート設定は持ち込まない。公式の [Docker 手順](https://forgejo.org/docs/v15.0/admin/installation/docker/)と[プロキシ設定](https://forgejo.org/docs/v15.0/admin/setup/reverse-proxy/)を参照。

1. 既存アプリの管理ディレクトリと分けた場所に配置。専用のサブドメインを決めてDNSを設定し、そのホスト名だけを `WG_HOST` に指定する。例は `git.band.example`。インストール時点でサポート中のLTS修正版とイメージのダイジェストを確認し、構成を検証する。
2. プロジェクト名は `waveform-forgejo`。既存アプリの Compose プロジェクトに混ぜない。外部公開前に単独起動し、初期化用 `prepare` が正常終了していることと、Forgejo が起動し、データと鍵が専用ボリュームにあることを確認する。初期化用コンテナは既存DBがあり鍵が失われていた場合に新しい鍵の生成を止める。
3. 管理者に2要素認証を求める場合は、サービス `waveform-forgejo` の `environment` に `FORGEJO__security__GLOBAL_TWO_FACTOR_REQUIREMENT: "admin"` を追加して反映する。管理者の作成にはコンテナ内で `forgejo admin user create` を使う。専用端末で `--admin --random-password --must-change-password=true` と管理者の `--username`、`--email` を指定。初回パスワードをログや共有資料に残さない。一般メンバーには管理者権限を渡さない。
4. 既存Caddyの設定をバックアップし、従来のネットワークを維持したまま Caddy だけを `waveform-forgejo_web` に追加する。Caddy の Compose 管理側でも外部ネットワークとして永続化する。Forgejo はホストへのポート公開なしで運用する。専用ホストのルーティング例は次のとおり。

```caddyfile
git.band.example {
    reverse_proxy waveform-forgejo:3000
}
```

5. 設定を検証して反映し、既存サイトと専用ホストの両方を確認する。管理者が初回パスワードを変更し多要素認証を設定。空の非公開リポジトリで初期版を登録し、メンバー招待前に `main` の保護を有効にして直接更新・マージを統合担当だけに制限する。Compose の起動だけではユーザーや保護ルールは作られない。
6. 実際の音声を扱う前に、停止中の専用ボリューム `/data` 全体と設定の暗号化バックアップ、隔離先での復元を試す。鍵とLFSを含める。サービスに支障があれば既存のルーティングを戻し、Forgejo だけを停止する。データ用ボリュームを削除しない。
