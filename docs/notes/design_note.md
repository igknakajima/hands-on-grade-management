# 設計用Note v0 — STEP 6入力候補

状態：作案。親Issue #1。原典要求以外の詳細設計・ACは人間による採否および独立評価前の候補。実装GOではない。

## 1. 原典と対象範囲

2026-12-02 AIゼミ Day 20「学習塾の成績管理アプリ」の手書き要件を転記（表記を読みやすく整理、原画像は非公開）。

| ID | 原典要求 |
|---|---|
| REQ-01 | 塾に通っている子供が自分の成績を見れる |
| REQ-02 | 自分の成績の推移を見れる |
| REQ-03 | 塾に通っている子供の親が子供の成績の推移を見れる |
| REQ-04 | 塾の先生がすべての子供の成績の推移を見れる |
| REQ-05 | 運営がすべての子供の成績の推移と志望校への合格率が見れる |

原典の課題：使用技術・構成を図示し、各信頼境界の脅威と対策を追加する。対象は架空データのみの閲覧MVP。成績入力・編集UI、実在者の登録、予測合格率、通知、外部学校連携は対象外。初期データは承認済み合成fixtureで供給する候補。

## 2. 最小業務モデル（候補Q1〜Q3）

| Entity | 識別・主要事実・関係 |
|---|---|
| Account | account_id、login_name（一意）、password_hash、role（STUDENT/PARENT/TEACHER/OPERATOR）、active |
| Student | student_id、display_name、account_id（STUDENTのAccountへの一意な参照） |
| GuardianLink | parent_account_id、student_id の複合識別。PARENTとStudentの多対多 |
| Exam | exam_id、exam_date、label |
| Grade | student_id、exam_id、subject の複合識別、score（整数0〜100） |
| School | school_id、display_name |
| Application | student_id、school_id、exam_year の複合識別、result（PENDING/PASS/FAIL）。志望校への受験事実 |

StudentとExamはGradeを介し多対多。StudentとSchoolはApplicationを介し多対多。Gradeがない試験は欠測であり0点ではない。参照先の存在・重複・値域をDB制約で守る。Accountのroleと関連先roleの整合は合成データ投入時とサービス契約で検証する（DB方式はQ3で確定）。scoreや成績推移、合格率を独立の正本として二重保存しない。

### 認可（Q1候補）

| role | 成績の参照対象 | 合格率 |
|---|---|---|
| STUDENT | 自分のみ、個別成績と推移 | 不可 |
| PARENT | GuardianLinkで結ばれた子供の推移 | 不可 |
| TEACHER | 全生徒の推移 | 不可 |
| OPERATOR | 全生徒の推移 | 学校・年度別の集計のみ |

認証済み主体はサーバ側セッションから特定し、クライアント入力のroleやaccount_idを信頼しない。未認証は401、認証済みの権限外は403（対象の存在やデータを返さない）。許可済み対象に成績がない場合は200・空配列。個人別一覧の権限を合格率へ流用しない。PARENTの推移には科目別点数系列を含めるが個別成績APIはSTUDENT本人に限定。講師・運営の全件は架空データの単一塾内を意味する。

### 成績・合格率（Q2候補）

試験日昇順、同日ならexam_id昇順、科目別に点数系列を取得。科目の混在や欠測の0補完なし。合格率は指定学校・年度の確定受験結果を母集団とし、PASS件数/(PASS+FAIL件数)×100、小数1桁の四捨五入。PENDINGは分母外、確定結果0件は rate=null とし「対象なし」表示。0%と区別。将来予測ではない。年度・学校ごとに一人1件（重複禁止）。

## 3. 最小UX・I/O（Q1〜Q3候補）

ログイン→許可された生徒・科目等を選択→成績表または推移グラフ→運営のみ学校/年度別集計→ログアウト。拒否・空・取得失敗を正常表示から区別。画面の非表示だけで認可しない。

| I/O | 候補契約 |
|---|---|
| POST /api/login | login_name/password、成功200とSecure/HttpOnly/SameSite=Lax Cookie、失敗401（一般的エラー） |
| POST /api/logout | セッション失効、204、以後旧セッション不可 |
| GET /api/students | 認可対象だけの student_id/display_name 一覧 |
| GET /api/students/{id}/grades | STUDENT本人の exam_id/exam_date/subject/score 一覧 |
| GET /api/students/{id}/trend?subject=... | 許可対象の指定科目の時系列 points（exam_id/date/score） |
| GET /api/pass-rates?school_id=...&year=... | OPERATORのみ、school_id/year/passed/decided/rate |
| GET / | ログイン/利用画面。対応APIの結果だけを表示 |

存在しない対象への認可・入力検証は情報漏洩防止を優先。未認証401、権限外403、認可された入力の形式/値域不正422、依存障害503（秘密や例外詳細なし）。読み取りAPIに書込副作用なし。認証の成功/失敗、認可拒否を非機密の監査情報として観測する。

## 4. 技術構成・信頼境界（Q3候補）

GitHub（公開、ソースのみ）→管理者による承認済みデプロイ→Render Free（Singapore候補、Python/FastAPI、HTML/JavaScript/Chart.js）→Neon Free（Singapore、PostgreSQL）。ローカル実装は外部接続なし、合成fixtureのサービス試験を先行。PostgreSQL固有の制約は許可されたPostgreSQL環境で確認し、別DBの代替を実証扱いしない。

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

| 境界/脅威 | 根拠・前提・影響 | 対策候補 | 残存リスク/担当 |
|---|---|---|---|
| B01/TH01 | REQ全般、通信傍受・Cookie漏洩 | HTTPS、Secure/HttpOnly Cookie、秘密非出力 | 実TLS未検証／管理者 |
| B02/TH02 | REQ01〜05、なりすまし・期限切れ | ハッシュ化パスワード、サーバ側失効可能セッション、認証失敗の一般化、ログイン試行制限 | セッション方式/制限Q3／設計・実装 |
| B02/TH03 | REQ01〜05、他者ID・role改変・親子関係外アクセス | サーバ側対象別認可、全APIで拒否、画面は補助 | 全経路の検査／実装 |
| B03/TH04 | REQ全般、SQL注入・不整合 | パラメータ化SQL、FK/一意/値域制約、読取権限分離 | 実DB制約未確認／実装・管理者 |
| B04/TH05 | 全般、公開Repoへの秘密/実データ混入、無断デプロイ | 環境変数、合成データ、手動デプロイ、公開前差分確認 | 履歴漏洩・実設定未確認／管理者 |
| B01/B03/TH06 | 全般、依存停止/無料枠制限 | 503/エラー表示、上限と停止・再構築手順、無断再試行なし | 実障害・無料条件未確認／管理者 |

検証対応はtest_spec.mdを参照。対策の設計は実効性の証明ではない。

## 5. 判断候補（採用前）

- Q1 A案：上記の4役割・対象別認可・閲覧MVP。利用者が操作できる範囲を固定する。
- Q2 A案：0〜100整数の科目別成績、確定受験結果から学校・年度別合格率、欠測と0を区別。
- Q3 A案：FastAPI/PostgreSQL、サーバ側セッション（ランダムなトークン、DBにはハッシュ・失効/有効期限、絶対有効期限8時間候補）、Argon2idパスワードハッシュ、同一オリジンの状態変更はOrigin検査、ログインは同一login_nameで5回失敗後15分拒否候補。ローカル合成fixtureで先行し、外部サービス接続は別GO。Python/依存版は環境照合後固定。スキーマ・SQL・証跡の細部は実装前に必要範囲確定。

各Qの採否・変更は親Issueで人間判断を記録する。独立評価・人間正式受入・実環境受取照合までは実装NO-GO。
