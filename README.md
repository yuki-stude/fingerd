# yukistude.dev finger サーバー 設置手順

`finger yuki@yukistude.dev`（または `finger 時々@yukistude.dev`）で自分のプロフィールが返ってくるようにする手順です。

## 前提（違っていたら教えてください）

- VPSは **Ubuntu 22.04/24.04 または Debian 12**（systemd と python3 が最初から入っているもの）
- VPSにはSSHでログインでき、`sudo` が使える
- `yukistude.dev` のDNSは自分で編集できる

## ファイル構成

```
fingerd.py               サーバー本体（Python標準ライブラリのみ、約200行）
profiles/
  index.txt              `finger @yukistude.dev` のとき返す一覧
  aliases.txt            別名の表（時々 = yuki など）
  yuki/profile.txt       プロフィール本文
  yuki/plan.txt          .plan（近況）。プロフィールの後ろに "Plan:" として付く
  gopher.txt             Gopherのトップメニューに出す文章
systemd/
  fingerd.socket         79番ポートをsystemdが開ける
  fingerd.service        サーバーを root 以外の使い捨てユーザーで動かす
  gopherd.socket         70番ポート（Gopher）
  gopherd.service        同じ fingerd.py を --gopher 付きで動かす
  fingerd-sync.timer     1分ごとにGitHubから profiles を取ってくる
  fingerd-sync.service   ↑で実際に git fetch するもの
```

**Pythonを選んだ理由**：VPSに最初から入っていて、ビルドもライブラリの追加も要らず、プロフィールの読み込みも1ファイルで読めるからです。Goにしたくなったら書き直せます。

## 1. プロフィールを書く

`profiles/yuki/profile.txt` と `plan.txt` の【】の部分を自分の内容に書き換えます。

- 本来のユーザー名（フォルダ名）は英字にしてあります。`時々` は `aliases.txt` で `yuki` の別名にしているので、どちらで聞いても同じものが返ります。全角の `ＹＵＫＩ` や大文字も受け付けます。
- 本文に日本語を書いてもUTF-8で返すので、いまどきの端末なら表示されます。古い端末で読まれるのも意識するなら、上のほうに英語の行を入れておくと安心です。
- 1行は80文字（全角なら40文字）以内に収めると、昔の端末っぽく崩れずに見えます。
- ファイルは毎回読み直すので、書き換えたら再起動なしですぐ反映されます。

## 2. 手元で試す（任意）

```sh
python3 fingerd.py --port 7979
# 別の端末で
printf 'yuki\r\n' | nc localhost 7979
printf '\r\n'     | nc localhost 7979     # 一覧
```

## 3. DNSをVPSに向ける

DNSの管理画面で、次のレコードを追加します（IPはVPSのもの）。

| 種類 | 名前 | 値 |
|---|---|---|
| A | `@`（yukistude.dev） | VPSのIPv4アドレス |
| AAAA | `@` | VPSのIPv6アドレス（あれば） |

すでに `yukistude.dev` でWebサイトを別の場所に置いている場合は、そちらを壊さないよう **`finger.yukistude.dev` のようなサブドメイン**を使う手もあります（その場合のコマンドは `finger yuki@finger.yukistude.dev`）。

確認：

```sh
dig +short yukistude.dev
```

## 4. VPSにファイルを置く

手元から（`finger` フォルダの1つ上で実行。`/tmp/fingerd` が無い状態で送ると、その名前でフォルダごとコピーされます）：

```sh
scp -r finger あなた@VPSのIP:/tmp/fingerd
```

VPS上で：

```sh
sudo mkdir -p /opt/fingerd
sudo cp -r /tmp/fingerd/fingerd.py /tmp/fingerd/profiles /opt/fingerd/
sudo chmod -R a+rX /opt/fingerd          # 使い捨てユーザーが読めるように
sudo cp /tmp/fingerd/systemd/fingerd.* /etc/systemd/system/
```

## 5. systemdで起動する

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now fingerd.socket
systemctl status fingerd.socket
```

仕組み：79番は特権ポートなので、**systemd（root）がポートだけ開けて**、最初の接続が来たときに `fingerd.py` を `DynamicUser`（その場で作られる権限のないユーザー）で起動して渡します。サーバー自身はroot権限を持たず、ファイルシステムも読み取り専用です。

ログを見る：

```sh
journalctl -u fingerd.service -f
```

## 6. ファイアウォールを開ける

ufwを使っている場合：

```sh
sudo ufw allow 79/tcp
```

**VPS会社の管理画面側のファイアウォール**（セキュリティグループなど）がある場合は、そちらでもTCP 79の受信を許可してください。

## 7. 外から試す

```sh
# fingerクライアントが無ければ: sudo apt install finger（macOSは最初から入っています）
finger yuki@yukistude.dev
finger 時々@yukistude.dev
finger @yukistude.dev

# ncでも同じことができます
printf 'yuki\r\n' | nc yukistude.dev 79
```

つながらないときの確認順：

1. VPS上で `printf 'yuki\r\n' | nc localhost 79` が返るか（返らなければsystemd側、`journalctl` を見る）
2. `dig` でIPが合っているか
3. ufwとVPS会社側のファイアウォール
4. 自分の回線が79番を止めていないか（職場・学校・一部のモバイル回線は止めていることがあります。スマホのテザリングなど別回線で試す）

## 入れてある安全対策

- クエリは1行256バイトまで。超えたら `Query too long.` を返して切断
- 10秒何も送ってこない接続は切断
- 同時接続は32まで。超えた分は黙って切断
- `user@host` の転送クエリは拒否（RFC 1288でも、踏み台に使われるので無効にすることが推奨されています）
- 返すのは `profiles/` の下の、存在するユーザーのファイルだけ。`../` などは `No such user.`
- 実行ユーザーは権限なし、システムは読み取り専用、メモリ上限64MB（`fingerd.service` 参照）

## .plan やプロフィールを更新する（GitHubにpush）

この `finger` フォルダはGitHubのリポジトリになっていて、VPSは1分ごとにGitHubの `main` を取りに行きます（`fingerd-sync.timer`）。なので更新は **pushするだけ** です。

```sh
git add profiles
git commit -m "update plan"
git push
```

1分ほどでfingerとGopherの両方に反映されます。GitHubのWeb画面で `plan.txt` を直接編集してコミットしても同じです（スマホからでも更新できます）。

- VPS上の `/opt/fingerd/repo` を直接書き換えても、次の同期でGitHubの内容に戻ります。書き換えは必ずGitHub側で。
- 同期されたもののうち、自動で使われるのは `profiles/` だけです。`fingerd.py` や `systemd/` を変えたときは、下の「コードを更新する」をやります。
- プロフィールには `Last updated: 2026-12-16 10:30 JST` の行が自動で付きます。`profile.txt` と `plan.txt` のうち新しいほうが、VPSに届いた時刻です。

### 最初の設定（1回だけ）

**手元（Windows）**：GitHubで空のリポジトリ（README等なし、Public）を作ってから：

```powershell
cd C:\Sites\fingerd\finger
git init -b main
git config user.email "（GitHubの Settings → Emails にある ～@users.noreply.github.com）"
git add .
git commit -m "first commit"
git remote add origin https://github.com/yuki-stude/fingerd.git
git push -u origin main
```

`git config user.email` はこのリポジトリだけの設定です。公開リポジトリのコミットにはメールアドレスが載るので、GitHubの非公開用アドレスにしておきます。

**VPS**：

```sh
sudo apt install -y git
sudo useradd --system --no-create-home --shell /usr/sbin/nologin fingerd-sync
sudo mkdir /opt/fingerd/repo
sudo chown fingerd-sync: /opt/fingerd/repo
cd /opt/fingerd && sudo -u fingerd-sync git clone https://github.com/yuki-stude/fingerd.git repo

sudo cp /opt/fingerd/repo/fingerd.py /opt/fingerd/
sudo cp /opt/fingerd/repo/systemd/* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fingerd-sync.timer
sudo systemctl restart fingerd.service gopherd.service
```

確認：

```sh
systemctl list-timers fingerd-sync.timer     # 次に動く時刻が出る
journalctl -u fingerd-sync.service -n 20     # エラーが出ていないか
printf 'yuki\r\n' | nc localhost 79          # Last updated: の行が出るか
```

### コードを更新する

`fingerd.py` や `systemd/` を変えてpushしたら、VPSで：

```sh
sudo cp /opt/fingerd/repo/fingerd.py /opt/fingerd/
sudo cp /opt/fingerd/repo/systemd/* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl restart fingerd.service gopherd.service
```

コードは自動では入れ替わりません（pushしたものが勝手に動き出さないように、ここだけは手で入れます）。

## Gopher（70番）

同じ `fingerd.py` を `--gopher` 付きで動かすと、同じ `profiles/` をGopherとして出します。

```
/                      トップメニュー（profiles/gopher.txt の文章 + ユーザー一覧）
/yuki                  yuki のメニュー（profile.txt, plan.txt, その他の .txt）
/yuki/profile.txt      本文
```

- `profiles/yuki/` に `.txt` を足すと、自動でメニューに並びます（ファイル名は英小文字・数字・`.` `_` `-` だけ）。
- `systemd/gopherd.service` の `--gopher-host` は、メニューのリンクに書かれるホスト名です。外からその名前でVPSに届くもの（DNSに登録したもの）にしてください。

手元で試す：

```sh
python3 fingerd.py --gopher --port 7070
curl gopher://localhost:7070/1/yuki
```

VPSに入れる。まず手元から送り直します（`/tmp/fingerd` が残っていると一段深い場所に入るので、先に消す）：

```sh
ssh あなた@VPSのIP "rm -rf /tmp/fingerd"
scp -r finger あなた@VPSのIP:/tmp/fingerd
```

VPS上で：

```sh
sudo cp /tmp/fingerd/fingerd.py /opt/fingerd/
sudo cp /tmp/fingerd/profiles/gopher.txt /opt/fingerd/profiles/
sudo chmod -R a+rX /opt/fingerd
sudo cp /tmp/fingerd/systemd/gopherd.* /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now gopherd.socket
sudo systemctl restart fingerd.service      # fingerd.py を新しくしたので
sudo ufw allow 70/tcp                        # ufwを使っている場合
```

さくらのVPSなら、コントロールパネルのパケットフィルターに **TCP 70** も追加します。

外から見る：

```sh
curl gopher://yukistude.dev/1/yuki/
```

Gopherブラウザなら [Lagrange](https://gmi.skyjake.fi/lagrange/)（Windows/Mac/Linux、日本語も表示できる）で `gopher://yukistude.dev` を開きます。

## 次にやれること

- Gemini（1965番）：同じ `profiles/` をGeminiでも出す（TLSが必要）
