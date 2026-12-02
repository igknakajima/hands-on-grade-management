# 設計用Note v1 — STEP 6固定評価候補

状態：Q1〜Q3方針採用済み、詳細設計・ATDDは独立評価／正式内容受入前。親Issue #1。実装GOではない。

## 1. 原典と対象範囲

2026-12-02 AIゼミ Day 20「学習塾の成績管理アプリ」の手書き要件を転記（表記を読みやすく整理、原画像は非公開）。

| ID | 原典要求 |
|---|---|
| REQ-01 | 塾に通っている子供が自分の成績を見れる |
| REQ-02 | 自分の成績の推移を見れる |
| REQ-03 | 塾に通っている子供の親が子供の成績の推移を見れる |
| REQ-04 | 塾の先生がすべての子供の成績の推移を見れる |
| REQ-05 | 運営がすべての子供の成績の推移と志望校への合格率が見れる |

原典の課題：使用技術・構成を図示し、各信頼境界の脅威と対策を追加する。対象は架空データのみの閲覧MVP。成績入力・編集UI、実在者の登録、予測合格率、通知、外部学校連携は対象外。初期データは承認済み合成fixtureで供給する。

## 2. 最小業務モデル（Q1〜Q3採用方針）

| Entity | 識別・主要事実・関係 |
|---|---|
| Account | account_id、login_name（一意）、password_hash、role（STUDENT/PARENT/TEACHER/OPERATOR）、active |
| Student | student_id、display_name、account_id（STUDENTのAccountへの一意な参照） |
| GuardianLink | parent_account_id、student_id の複合識別。PARENTとStudentの多対多 |
| Exam | exam_id、exam_date、label |
| Grade | student_id、exam_id、subject の複合識別、score（整数0〜100） |
| School | school_id、display_name |
| Application | student_id、school_id、exam_year の複合識別、result（PENDING/PASS/FAIL）。志望校への受験事実 |

StudentとExamはGradeを介し多対多。StudentとSchoolはApplicationを介し多対多。Gradeがない試験は欠測であり0点ではない。参照先の存在・重複・値域をDB制約で守る。Accountのroleと関連先roleの整合は合成データ投入時とサービス契約で検証する（下記物理契約）。scoreや成績推移、合格率を独立の正本として二重保存しない。

### 認可（Q1採用）

| role | 成績の参照対象 | 合格率 |
|---|---|---|
| STUDENT | 自分のみ、個別成績と推移 | 不可 |
| PARENT | GuardianLinkで結ばれた子供の推移 | 不可 |
| TEACHER | 全生徒の推移 | 不可 |
| OPERATOR | 全生徒の推移 | 学校・年度別の集計のみ |

認証済み主体はサーバ側セッションから特定し、クライアント入力のroleやaccount_idを信頼しない。未認証は401、認証済みの権限外は403（対象の存在やデータを返さない）。許可済み対象に成績がない場合は200・空配列。個人別一覧の権限を合格率へ流用しない。PARENTの推移には科目別点数系列を含めるが個別成績APIはSTUDENT本人に限定。講師・運営の全件は架空データの単一塾内を意味する。

### 成績・合格率（Q2採用）

試験日昇順、同日ならexam_id昇順、科目別に点数系列を取得。科目の混在や欠測の0補完なし。合格率は指定学校・年度の確定受験結果を母集団とし、PASS件数/(PASS+FAIL件数)×100、小数1桁の四捨五入。PENDINGは分母外、確定結果0件は rate=null とし「対象なし」表示。0%と区別。将来予測ではない。年度・学校ごとに一人1件（重複禁止）。

## 3. 最小UX・I/O（Q1〜Q3採用方針）

ログイン→許可された生徒・科目等を選択→成績表または推移グラフ→運営のみ学校/年度別集計→ログアウト。拒否・空・取得失敗を正常表示から区別。画面の非表示だけで認可しない。

| I/O | 評価対象契約 |
|---|---|
| POST /api/login | login_name/password、成功200とSecure/HttpOnly/SameSite=Lax Cookie、失敗401（一般的エラー） |
| POST /api/logout | セッション失効、204、以後旧セッション不可 |
| GET /api/students | 認可対象だけの student_id/display_name 一覧 |
| GET /api/students/{id}/grades | STUDENT本人の exam_id/exam_date/subject/score 一覧 |
| GET /api/students/{id}/trend?subject=... | 許可対象の指定科目の時系列 points（exam_id/date/score） |
| GET /api/pass-rates?school_id=...&year=... | OPERATORのみ、school_id/year/passed/decided/rate |
| GET / | ログイン/利用画面。対応APIの結果だけを表示 |

存在しない対象への認可・入力検証は情報漏洩防止を優先。未認証401、権限外403、認可された入力の形式/値域不正422、依存障害503（秘密や例外詳細なし）。読み取りAPIに書込副作用なし。認証の成功/失敗、認可拒否を非機密の監査情報として観測する。

## 4. 技術構成・信頼境界（Q3採用方針）

GitHub（公開、ソースのみ）→管理者による承認済みデプロイ→Render Free（Singapore候補、Python/FastAPI、HTML/JavaScript/Chart.js）→Neon Free（Singapore、PostgreSQL）。E0のローカルコード作成は外部接続なし。合成fixtureのサービス試験の主証拠は許可済みE1 CIで生成し、E0の許可済み補助検査とは区別する。PostgreSQL固有の制約は許可されたPostgreSQL環境で確認し、別DBの代替を実証扱いしない。

```mermaid
flowchart TD
 subgraph L["ローカル端末（灰）"]
  U["生徒・保護者・講師・運営 / Browser"]
 end
 subgraph R["Render / クラウド（青）"]
  A["Web/API"]
  P["認証・認可（紫）"]
  S["参照・集計サービス"]
 end
 subgraph N["Neon / クラウド"]
  D[("PostgreSQL（緑）")]
 end
 G["GitHub・管理者デプロイ（橙）"]
 U -->|"B01 HTTPS・要求/応答"| A
 A -->|"B02 主体/権限の検証"| P
 P -->|"認可済み操作"| S
 S -->|"B03 TLS・SQL/結果"| D
 G -->|"B04 承認済みソース/設定"| A
 classDef local fill:#e2e8f0,color:#111827
 classDef app fill:#dbeafe,color:#111827
 classDef auth fill:#f3e8ff,color:#111827
 classDef db fill:#dcfce7,color:#111827
 classDef dev fill:#ffedd5,color:#111827
 class U local
 class A,S app
 class P auth
 class D db
 class G dev
 linkStyle 0,1,3,4 stroke:#dc2626,stroke-width:2px,stroke-dasharray:5 3
```

赤破線は信頼境界を横断するフロー。B02は論理認可境界であり別ホストを意味しない。ブラウザでJSとグラフを実行する。

| 境界/脅威 | 根拠・前提・影響 | 対策 | 残存リスク/担当 |
|---|---|---|---|
| B01/TH01 | REQ全般、通信傍受・Cookie漏洩 | HTTPS、Secure/HttpOnly Cookie、秘密非出力 | 実TLS未検証／管理者 |
| B02/TH02 | REQ01〜05、なりすまし・期限切れ | ハッシュ化パスワード、サーバ側失効可能セッション、認証失敗の一般化、ログイン試行制限 | 実効性未確認／設計・実装 |
| B02/TH03 | REQ01〜05、他者ID・role改変・親子関係外アクセス | サーバ側対象別認可、全APIで拒否、画面は補助 | 全経路の検査／実装 |
| B03/TH04 | REQ全般、SQL注入・不整合 | パラメータ化SQL、FK/一意/値域制約、読取権限分離 | 実DB制約未確認／実装・管理者 |
| B04/TH05 | 全般、公開Repoへの秘密/実データ混入、無断デプロイ | 環境変数、合成データ、手動デプロイ、公開前差分確認 | 履歴漏洩・実設定未確認／管理者 |
| B01/B03/TH06 | 全般、依存停止/無料枠制限 | 503/エラー表示、上限と停止・再構築手順、無断再試行なし | 実障害・無料条件未確認／管理者 |

検証対応はtest_spec.mdを参照。対策の設計は実効性の証明ではない。

## 5. 採用Decisionと詳細契約

- [Q1：閲覧MVP](https://github.com/igknakajima/hands-on-grade-management/issues/1#issuecomment-7331662061)
- [Q2：加工データ](https://github.com/igknakajima/hands-on-grade-management/issues/1#issuecomment-7331696540)
- [Q3：技術・認証・API/DB](https://github.com/igknakajima/hands-on-grade-management/issues/1#issuecomment-7331727234)

以下は採用方針の具体化として今回の独立評価に付す。実装は仕様受入と個別GO後のみ。

### 5.1 物理データ契約

業務IDは不透明な1〜64文字のASCII英数字・ハイフン・アンダースコア（fixtureのA1/S1等を直接使用可能）。全表のPK、業務必須列はNOT NULL。Account.login_name は1〜64文字、完全一致・一意。role は4値のCHECK、active はboolean。Student.account_id は一意なFK。GuardianLinkは親AccountとStudentへのFK。GradeはStudent/ExamへのFK、複合PK、subjectは「数学」「英語」の2値（演習用）、scoreはsmallint・0〜100 CHECK。Exam.exam_dateはdate。ApplicationはStudent/SchoolへのFK、複合PK、exam_yearはinteger 1900〜2100、resultは3値CHECK。名前・labelは空でない最大100文字。参照先削除はRESTRICT。StudentのAccountがSTUDENT、GuardianLinkのAccountがPARENTであることは合成seed投入時のトランザクション内検証とサービスのfail closedで保証する。MVPではAccount.roleと関連付けを変更するAPIなし。正本の業務行への書込はアプリDB主体に付与しない。

技術表：Session(token_hash PK, account_id FK, issued_at, expires_at, revoked_at nullable)、LoginThrottle(login_name PK, failure_count integer 0〜5, blocked_until nullable)。時刻はUTC timestamptz。秘密トークンはCSPRNG 32バイト以上を生成し、SHA-256 digestのみDBに保持。生トークンはCookie以外に出さない。LoginThrottleはアカウント存在の有無にかかわらず同じ規則、同じlogin_nameの更新をトランザクションで直列化し5回目の失敗時刻+15分まで拒否。期限到達でリセット、成功時にもリセット。期限内の拒否で期限延長しない。未知・inactiveも一般401とし、未知アカウントの検証には同等コストのダミーハッシュを利用する。試行制限中は429の一般応答。Argon2idはライブラリの安全な既定値を用い、実装前に依存版と設定を固定する。

### 5.2 API詳細

- すべてJSON（GET /はHTML、logout成功は本文なし）。成功形：loginは {role}、studentsは {students:[{student_id,display_name}]}、gradesは {grades:[{exam_id,exam_date,subject,score}]}、trendは {points:[{exam_id,date,score}]}、pass-ratesは {school_id,year,passed,decided,rate}。日付YYYY-MM-DD、一覧はID昇順、gradesは日付→exam_id→subject昇順。rateは数値またはnull、小数1桁で表示。
- 認証前に業務データを読まない。認証済みでも権限外・不存在生徒IDは403（同一エラー形）。認可された入力に対してsubjectは上記2値、yearは1900〜2100の整数、学校ID形式不正は422、存在しない学校IDは404。エラーは {error:code} のみ。401=UNAUTHENTICATED、403=FORBIDDEN、404=NOT_FOUND、422=INVALID_INPUT、429=RATE_LIMITED、503=UNAVAILABLE。未知のloginや誤PWは共に401。FastAPIの既定エラー詳細を公開しない。認証情報やDB例外は応答・ログに含めない。
- login/logout POSTではOriginが構成済み正規HTTPSオリジンと完全一致することを先に検査（欠落も403）。Cookie名 session、Secure、HttpOnly、SameSite=Lax、Path=/、Domain指定なし、Max-Age=28800。ログイン成功ごとに新規トークン、提示された旧セッションは失効。logoutでは現在セッションを失効しCookie削除。期限は now >= expires_at で失効、延長しない。全読取APIでactiveと現在の役割・関連を検査。E1は合成HTTPS origin/時計で確認し、実TLSの証明としない。
- 参照SQLは固定テンプレート・bind parameter。業務データ読取と技術セッション/制限表の更新権限を分離し、Migration/seed主体は別。GET APIでは業務・技術表の更新なし。ログは非機密の操作種別・結果・時刻のみ。障害は503に変換、無断再試行なし。
- UIは同一オリジンでAPI利用、データ表示には安全なテキスト描画を使用し未検証HTMLを挿入しない。認証/閲覧拒否時に以前の表示を消去し、空・0点・0%・対象なし・障害を区別。Chart.jsは固定資材から供給する候補（外部CDNへの依存は追加判断）。アプリ起動に実DB接続が必要な場合の起動条件はE2許可で確定。

## 6. 残る実行前条件

Python/依存版・オフライン供給資材、実パス/主体/保護、許可されたDB主体・接続/正規Origin、実行時間上限は未確定。環境照合と人間許可で固定する。実装に必要な条件が不足する範囲はHOLD。独立評価・正式内容受入・個別GO前にコード作成しない。

