<!--
CIA — Marketing & Go-to-Market message for software houses.
Draft 1 (grounded in the product's actual current features). Edit freely.
All claims here are kept honest on purpose: CIA's identity is "evidence-based, never overclaim".
Avoid turning any line into "full security audit" / "finds all vulnerabilities" — see "ما نقولوش أبداً".
-->

# CIA — Codebase Intelligence Auditor
## الرسالة التسويقية + خطة التسويق لـ software houses

> ملاحظة: ده draft أول وملف شغل داخلي (رسالة + خطة GTM). فيه افتراضين محتاجين قرارك في الآخر (اللغة النهائية، السوق المستهدف، وموديل البيع). النصوص الجاهزة متوفّرة بالعربي والإنجليزي عشان تستخدم اللي يناسب العميل.
>
> **للتسليم للعميل:** في نسخة صفحة واحدة نضيفة ومنفصلة — [`docs/ONE_PAGER.en.md`](docs/ONE_PAGER.en.md) (إنجليزي) و[`docs/ONE_PAGER.ar.md`](docs/ONE_PAGER.ar.md) (عربي) — من غير أقسام الـ GTM الداخلية دي.

---

## 1) التموضع في جملة واحدة (Positioning)

**عربي:**
> CIA منصّة **تعمل بالكامل على جهازك** بتفحص أرشيف ضخم من مشاريع السوفتوير دفعة واحدة، وتطلّعلك تقارير **مبنية على أدلّة** (كل نتيجة بـ `path:line`) عن الكود والأمن والجودة والمعمارية والتبعيات — من غير ما سطر كود واحد يخرج برّه الجهاز.

**English:**
> CIA is a **local-first** platform that audits an entire portfolio of codebases in one pass and produces **evidence-based** reports (every finding carries `path:line`) on code, security, quality, architecture and dependencies — **without a single line of source ever leaving the machine**.

**Elevator pitch (30 ثانية):**
> "لو عندكم عشرات المشاريع لعملاء — كود موروث، due diligence، أو تسليمات — CIA بيفحصهم كلهم محلياً على جهازكم، ويطلّع تقارير جاهزة للعميل (PDF/DOCX/XLSX) بأدلّة على كل نتيجة: ثغرات أمنية معروفة، أسرار متسرّبة، مشاكل جودة، خرائط معمارية وERD، وتكرار/إعادة استخدام عبر المشاريع. من غير ما الكود يخرج من عندكم — وده أهم حاجة لما تكون شغّال تحت NDA."

**CIA بيكمّل، مش بينافس:**
> CIA طبقة أولى (first-pass) محلية بتشتغل **جنب** أدواتك الأمنية، مش بديل عنها. **مش** بديل عن أداة SAST/DAST متخصّصة، ولا pentest، ولا مراجعة بشرية، ولا كومبايلر X++ بتاع مايكروسوفت — للّي الأدوات دي بتعمله كويس، كمّل بيها. CIA بيحاول يكون مفيد في الفجوة اللي بيسيبوها: شغل offline كامل تحت NDA، فحص بورتفوليو كامل في مرّة واحدة، وقراءة X++/D365 F&O اللي أدوات SAST الكبيرة مابتحلّلهاش. كل نتيجة candidate للمراجعة مش إثبات، و«غياب النتائج لا يعني الأمان».
>
> *EN:* CIA is a local-first, first-pass layer that works **alongside** your security tools — not a competitor to them and not a replacement for a dedicated SAST/DAST product, a penetration test, human review, or the Microsoft X++ compiler. It aims to be useful in the gap they leave (offline under NDA, portfolio-scale, X++/D365 that mainstream SAST doesn't parse). Every finding is a candidate to review, never proof.

---

## 2) المشكلة اللي بنحلّها لـ software houses

- **الكود الموروث/الجديد**: مطوّر لازم يفهم مشروع عميل بسرعة (onboarding) — منين يبدأ؟ إيه المعمارية؟ إيه قاعدة البيانات؟
- **الـ due diligence / الاستحواذ**: محتاج تقييم سريع وموثّق لجودة وأمن كود قبل ما تشتري/تورث/تسلّم.
- **السريّة (NDA)**: كود العميل حسّاس — مينفعش يترفع على خدمة cloud. أغلب أدوات الـ SAST/SCA السحابية بترفع الكود أو ميتاداتا.
- **البورتفوليو كبير**: عندك عشرات/مئات المشاريع — محتاج تفحصهم كلهم مرّة واحدة مش مشروع مشروع.
- **تقارير للعميل**: محتاج مخرجات احترافية تسلّمها للعميل تبرّر الميزانية (refactor، أمن، سداد tech debt).
- **تكرار وهدر**: نفس الكود متكرر عبر مشاريع كتير — فرص توحيد وإعادة استخدام = توفير فلوس.

---

## 3) لمين بالظبط (الشرائح المستهدفة)

| الشريحة | الوجع | الربط بـ CIA |
|---|---|---|
| **Dev shops / agencies** عندها مشاريع عملاء كتير | onboarding بطيء، جودة متفاوتة بين الفرق | فحص بورتفوليو + خرائط معمارية + تقارير جودة موحّدة |
| **استشاريو ERP / Microsoft D365 F&O** | تقييم تخصيصات وموديلات معقّدة | **موديول D365 F&O مخصّص** (موديلات، خريطة عمليات، diagnostics) |
| **Due diligence / M&A / tech audits** | تقييم موثّق وسريع لكود طرف تالت | تقارير مبنية على أدلّة + honest coverage |
| **مقاولو القطاع الحكومي / العربي** | تقارير بالعربي، سريّة تامّة | **تقارير PDF بالعربي (RTL)** + local-first |
| **فرق مهتمّة بالأمن تحت NDA** | ممنوع رفع الكود | **مفيش رفع للكود إطلاقاً**، ومفيش تنفيذ لكود الأرشيف |

---

## 4) المميّزات كـ benefits (features → قيمة)

> كل دي مميزات موجودة فعلاً في المنتج دلوقتي.

- **محلّي وخاص 100%** — بيشتغل على جهازك، binds على `127.0.0.1`، ومبيبعتش أي حاجة برّه افتراضياً.  
  *القيمة:* تفحص كود العميل تحت NDA من غير قلق — ميزة بيع رقم 1 للاستشاريين.
- **فحص بورتفوليو كامل من ZIP واحد** — عشرات المشاريع في run واحد، مع discovery تلقائي للمشاريع.  
  *القيمة:* توفير وقت ضخم بدل الفحص مشروع مشروع.
- **آمن مع الأرشيفات غير الموثوقة** — بيوقف Zip Slip، symlinks، zip bombs… و**مبينفّذش أي كود** من الأرشيف.  
  *القيمة:* تقدر تفحص كود مجهول المصدر بأمان.
- **طبقة أمن ساكنة (static) متعدّدة** — ثغرات معروفة عبر قاعدة بيانات حيّة (OSV/Trivy)، أسرار متسرّبة (مع تحقّق من الشكل offline)، إعدادات IaC خاطئة (Checkov)، قواعد Semgrep (27 قاعدة، 7 لغات)، وتتبّع تدفّق البيانات (taint) لبايثون داخل وعبر الدوال والملفات.  
  *القيمة:* طبقة أمن أولى محترمة — **بصدق**: دي طبقة static مش بديل عن pentest.
- **خرائط معمارية + ERD + DFD (draw.io)** — خريطة بورتفوليو، مكوّنات كل مشروع، قاعدة البيانات (جداول + علاقات، بدعم Django/SQLAlchemy/**Odoo**)، وDFD. تفتح مجاناً في diagrams.net وتتصدّر Visio.  
  *القيمة:* onboarding سريع للكود الموروث + مخرجات تسلّمها للعميل.
- **خريطة الكود التفاعلية (أي لغة)** — تبويب **Code Map** في الـ dashboard: يرسم ملفّات الكود المصدري وحوافّ الـ import المُحَلّة بينها لأي لغة محلَّلة (Python وJava وJS/TS وC# وC/C++ وPHP)، مع تتبّع الأثر (ما يستورده الملف وما يستورده غيرُه)، و**نقاط التغيير الساخنة (hotspots)** بترتيب fan-in، و**دائرة الأثر (blast radius)** — "لو غيّرت الملف ده، أختبر إيه؟" — و**Inside the file**: تفصيل على مستوى الدوال والكلاسات بالتعقيد والنتائج داخل كل رمز.  
  *القيمة:* onboarding أسرع للكود الموروث وتخطيط تغيير أأمن. **بصدق:** الحوافّ استيرادات *ساكنة* لا رسم استدعاءات وقت تشغيل؛ ومجموعة الأثر تعني "قد يتأثر" لا إثبات؛ وده عرض بنية ومخاطر لا call graph مُفبرَك.
- **ذكاء عبر المشاريع** — اكتشاف التكرار وفرص إعادة الاستخدام عبر البورتفوليو.  
  *القيمة:* pitch توفير تكلفة للعميل (توحيد، أقل صيانة).
- **موديول Microsoft Dynamics 365 F&O** — تحليل متعمّق للموديلات، خريطة العمليات (incl. القطاع الحكومي)، diagnostics، **وطبقة أمان لـ X++ عبر 27 عائلة**: حقن SQL (`executeQuery`/`executeUpdate`)، حقن range الكويري (مدخل في `QueryBuildRange.value()` من غير `queryValue`/`SysQuery::value`)، SQL مباشر بيتخطّى أمان الـ AOS (`Connection`/`UserConnection`)، reflection غير آمن (`SysDictClass`/`DictClass` بكلاس مختار من المدخل)، deserialization غير آمن (`BinaryFormatter`/`NetDataContractSerializer`)، crypto ضعيف (MD5/SHA-1/DES/RC4/ECB)، credentials متحطّطة في الكود (`set_Password`/`NetworkCredential`)، مفتاح تشفير متحطّط في الكود (key/IV/salt literal في `set_Key`/`Rfc2898DeriveBytes`)، عشوائية غير آمنة/PRNG ضعيف (`System.Random`/`RandomGenerate` لقيمة أمنية)، حقن LDAP/AD (مدخل في فلتر `DirectorySearcher`)، XSS (مدخل بيتكتب HTML من غير encoding عبر `setHtml`/`Response.Write`)، حقن XPath (مدخل في `SelectNodes`/`SelectSingleNode`)، open redirect (`Response.Redirect` لوجهة من المدخل)، حقن ترويسة الإيميل/SMTP (مدخل في `addTo`/`setSubject`)، حقن اللوجز/log forging (مدخل في `info`/`error`/`infolog.add` من غير تنظيف CR/LF)، تسريب بيانات حساسة في اللوجز (password/token/connection string في log sink)، format string غير متحكَّم فيه (مدخل مستخدم كـ format string في `strFmt`/`String::Format`)، رفع صلاحيات خطر عبر `.assert()` على صلاحية CAS (`SqlStatementExecutePermission`/`InteropPermission`)، تعريض الـ exception (stack trace/`ToString()` بيتكتب لمستخدم عبر log)، صلاحية ناقصة على entry point (ميثود متعرّضة للـ client بـ `[SysEntryPointAttribute(false)]` بتطفّي فحص الصلاحيات)، ملف مؤقّت غير آمن (اسم متوقَّع عبر `System.IO.Path::GetTempFileName()` أو مسار temp ثابت زي `C:\Temp`/`/tmp`)، حقن الكود (`runBuf`/`evalBuf`)، حقن الأوامر، path traversal، SSRF، XXE (إعداد XML غير آمن)، وعزل الكيانات القانونية/cross-company — مع تمييز **data-flow** (مدخل مستخدم فعلاً وصل للـ sink) مقابل **pattern**، وقواعد Best-Practice إضافية.  
  *القيمة:* تخصّص نادر مفيد لاستشاريي ERP — أدوات SAST الكبيرة مابتحلّلش X++ عادةً، فـ CIA بيملا الفجوة دي بدل ما ينافس. **بصدق:** تحليل static داخل العنصر (element-scoped)، مش الـ compiler بتاع مايكروسوفت وبيكمّله مش بيستبدله، وكل نتيجة candidate للمراجعة مش إثبات استغلال.
- **مؤشّر مخاطر للمحفظة + تتبّعه عبر الزمن** — رقم واحد (0–100) بنطاق (low/medium/high/critical) لكل تشغيل، ولوحة بتوضّح المؤشّر طالع ولا نازل عبر كل تشغيلات نفس المحفظة.  
  *القيمة:* رقم تنفيذي واحد تتابع بيه تحسّن الأمن (أو تدهوره) عبر الزمن — مقياس حتمي قابل للتفسير، **مش تنبؤ ولا ضمان**.
- **فحص حزم Android (APK)** — manifest، صلاحيات، مكوّنات مكشوفة، توقيع، أسرار — من غير decompile.
- **تقارير احترافية بأدلّة** — PDF / DOCX / XLSX / HTML / JSON، كل نتيجة بـ `path:line`، و**تقارير بالعربي (RTL)**.  
  *القيمة:* تسلّمها للعميل مباشرة، وبالعربي للسوق العربي/الحكومي.
- **صدق في التغطية** — التقرير بيقول صراحةً "INCOMPLETE — FULL COVERAGE NOT ACHIEVED" لو الشروط ماتحقّقتش، وكل عبارة متصنّفة (observed / static / hypothesis / recommendation).  
  *القيمة:* ثقة ومصداقية — مش هتتحرج قدّام العميل بادّعاء غلط.
- **قابل للاستئناف + cache** — الـ runs المقطوعة بتكمّل، والملفات اللي ماتغيّرتش مابتتعادش.
- **مجاني من قيود الـ cloud** — مفيش per-seat SaaS، مفيش رفع كود، مفيش lock-in.

---

## 5) ليه CIA مفيد ومختلف (من غير ما يدّعي إنه "أحسن" من حد)

> النبرة هنا متواضعة بقصد: دي حاجات CIA بيعملها كويس في سياقه، **مش** مقارنة تقول إنه يغلب أدوات تانية.

1. **Local-first حقيقي** — بيشتغل كله على جهازك، مفيش رفع للكود. ده بيخلّيه **ممكن أصلاً** في سياق NDA/حكومي/بنوك اللي أدوات الـ cloud ممنوعة فيه — فجوة بيملاها، مش منافسة.
2. **مستوى البورتفوليو** — مش أداة لـ repo واحد؛ بتفحص أرشيف مشاريع كامل وتطلّع ذكاء عبرها (تكرار/إعادة استخدام).
3. **الصدق كسياسة** — مفيش "we find all vulnerabilities"، ومفيش ادّعاء إننا بديل عن أي أداة قائمة. ده بيبني ثقة بدل ما يكسرها.
4. **تخصّص D365 F&O** — قليل جداً من الأدوات بتقرا X++/الـ AOT، فـ CIA بيملا فجوة هنا بدل ما ينافس في حتة مليانة أدوات.
5. **تقارير عربي (RTL)** — ميزة نادرة للسوق العربي والحكومي.
6. **مخرجات جاهزة للتسليم** — التقرير نفسه هو المنتج اللي العميل بيدفع فيه.

---

## 6) حالات استخدام (use cases) تبيع لوحدها

- **"ورثنا كود عميل من فريق قديم"** → خرائط معمارية + ERD + inventory = فهم في ساعات مش أسابيع.
- **"عايزين نقيّم كود قبل ما نشتري شركة / نستلم مشروع"** → تقرير due-diligence موثّق بأدلّة.
- **"العميل قلقان على الأمن بس مش موافق الكود يخرج"** → فحص محلّي كامل تحت NDA.
- **"عندنا 40 مشروع ومش عارفين فين التكرار"** → ذكاء عبر المشاريع + فرص توحيد.
- **"مشروع D365 معقّد"** → موديول D365 المخصّص.
- **"محتاجين تقرير بالعربي لجهة حكومية"** → PDF عربي RTL.

---

## 7) الصدق كنقطة بيع (التعامل مع الاعتراضات)

- **"هو ده بديل pentest؟"** → لأ، وبنقولها بصراحة. CIA طبقة **static آمنة** (SCA حيّة، أسرار، misconfig، taint). للـ audit الرسمي بيتكمّل بـ DAST + pentest بشري. الصراحة دي هي اللي بتخلّي العميل يثق في باقي التقرير.
- **"بيلاقي كل الثغرات؟"** → مفيش أداة بتعمل ده. CIA بيقول "absence of findings is not evidence of security" — وده بيحميك قانونياً وبيبني مصداقية.
- **"الكود بتاعنا سرّي"** → بالظبط عشان كده CIA local-first ومبيرفعش حاجة.

---

## 8) إزاي تسوّقها (Go-to-Market)

### أ) القنوات
- **LinkedIn** (أقوى قناة لـ B2B dev): بوستات حالات استخدام + screenshots من تقرير/ERD.
- **شبكات شركاء Microsoft / مجتمعات D365** (للموديول المتخصّص).
- **Outreach مباشر** لمديري الـ delivery / CTOs في software houses.
- **Lead magnet**: "تقرير تجريبي مجاني على مشروع واحد" — التقرير نفسه بيبيع.
- **ورشة/ويبينار**: "إزاي تعمل due-diligence لكود عميل في ساعة من غير ما الكود يخرج من عندك".

### ب) الرسالة لكل شريحة (angle)
- Agencies → **السرعة والتوحيد** عبر مشاريع كتير.
- D365 consultants → **التخصّص**.
- Due-diligence/M&A → **التوثيق والمصداقية**.
- حكومي/عربي → **السريّة + تقارير عربي**.

### ج) موديلات بيع محتملة (محتاجة قرارك — سيكشن 11)
1. **License للأداة** (per-seat / per-machine / agency site-license).
2. **Audit-as-a-service**: إنت تبيع تقارير/تقييمات وتستخدم CIA كأداة داخلية.
3. **White-label**: تقارير باسم الـ software house.
4. **Freemium**: فحص مشروع واحد مجاني، البورتفوليو/التقارير الكاملة مدفوعة.

> توصية: لو السوق software houses، **audit-as-a-service + agency license** غالباً أسرع في الإيراد من بيع licenses فردية.

### د) الدليل العملي للبيع
- جهّز **sample report** (موجود مجلّد `samples/`) كـ PDF تبعته قبل الاجتماع.
- جهّز **demo بورتفوليو** صغير (3–5 مشاريع) تعرض عليه الفحص لايف.
- أبرز الـ **ERD + خريطة المعمارية** في أول دقيقة — دي اللي بتبهر.

---

## 9) نصوص جاهزة للنسخ (Copy)

### Taglines
- **AR:** "افحص بورتفوليو الكود بالكامل — محلياً، بأدلّة، من غير ما سطر يخرج من عندك."
- **EN:** "Audit your whole code portfolio — locally, with evidence, without a single line leaving your machine."
- بدائل EN: "Evidence-based code intelligence. Zero cloud. Zero source leaving your machine." · "From inherited code to a client-ready report — in one local pass."

### One-liner لكل feature (bullets لـ one-pager / deck)
- 🔒 Local-first — no source ever leaves the machine (built for NDAs).
- 📦 Portfolio-scale — audit many projects from one ZIP in a single pass.
- 🧾 Evidence-based — every finding has `path:line`; honest coverage, never overclaims.
- 🛡️ Security layer — live SCA (OSV/Trivy), leaked secrets, IaC misconfig (Checkov), Semgrep, Python taint.
- 🗺️ Architecture + ERD + DFD diagrams (draw.io → Visio) for fast onboarding.
- 🕸️ Interactive Code Map (any language) — file import/impact graph, change hotspots (fan-in), blast radius ("if I change this, what do I retest?"), and a function/class drill-down. Static imports, not a runtime call graph.
- ♻️ Cross-project reuse & duplication intelligence.
- 🧩 Dynamics 365 F&O specialized module — X++ security across 27 families (SQL / query-range / code / command / path / SSRF / LDAP / XSS / XPath / open-redirect / e-mail-header / log injection / format string, XXE, cross-company legal-entity isolation, direct SQL bypassing AOS security, unsafe reflection, insecure deserialization, weak cryptography, hard-coded credentials, hard-coded cryptographic keys, insecure randomness / weak PRNG, sensitive data in logs, dangerous privilege assertion, exception exposure, missing authorization on an entry point, insecure temporary file), data-flow vs pattern, plus best-practice rules. Mainstream SAST tools don't parse X++, so this fills a gap rather than competing with them — and it complements, never replaces, the Microsoft compiler and Best Practice checks.
- 🧮 Portfolio security risk index (0–100) with a trend board across runs — a deterministic, explainable heuristic (never a prediction).
- 🌐 Arabic (RTL) reports — PDF/DOCX/XLSX/HTML/JSON.

### LinkedIn post (EN, ready)
> Most code-audit tools send your clients' source to the cloud. We couldn't.
> CIA runs 100% on your machine: point it at a ZIP of your whole project portfolio and it produces client-ready reports — security (live SCA, secrets, IaC, taint), quality, architecture + ERD diagrams, an interactive code map with change hotspots & blast radius, and cross-project reuse — every finding with file:line, and honest coverage (it never claims to "find everything").
> Perfect for software houses auditing inherited or client code under NDA.
> Want a free sample report on one of your projects? DM me.

### Cold email / DM (AR، قصير)
> أهلاً [الاسم]، شايف إنكم بتشتغلوا على مشاريع عملاء كتير. عندنا أداة بتفحص بورتفوليو الكود بالكامل **محلياً على جهازكم** (الكود مبيخرجش برّه — مهم للـ NDA)، وتطلّع تقارير جاهزة للعميل: أمن، جودة، خرائط معمارية وERD، وتكرار عبر المشاريع — كل نتيجة بأدلّة. ممكن أبعتلكم **تقرير تجريبي مجاني على مشروع واحد عندكم**؟

---

## 10) اللي ما نقولوش أبداً (عشان نفضل صادقين + قانونياً آمنين)

- ❌ "فحص أمني كامل / شامل" أو "full security audit".
- ❌ "بيلاقي كل الثغرات" / "guarantees your code is secure".
- ❌ "بديل عن pentest / DAST / مراجعة بشرية".
- ❌ "أحسن من" أو "بينافس" أو "بيغلب" أداة قائمة (SAST/DAST/أي vendor).
- ❌ أي رقم دقّة (accuracy %) من غير سند.
- ✅ بدالهم: "طبقة static آمنة"، "مبني على أدلّة"، "غياب النتائج لا يعني الأمان"، "**بيكمّل** الأدوات القائمة ويتكامل مع pentest للـ audit الرسمي".

---

## 11) قرارات محتاجة منك عشان أظبّط النسخة النهائية

1. **اللغة النهائية للمواد**: عربي، إنجليزي، ولا الاتنين؟
2. **السوق المستهدف**: مصر / الخليج / عالمي؟ (بيغيّر النبرة والقنوات)
3. **موديل البيع**: license للأداة، audit-as-a-service، white-label، ولا freemium؟
4. **الشكل المطلوب بعد كده**: one-pager PDF؟ عرض (slides/deck)؟ landing page؟ لينكد-إن carousel؟
