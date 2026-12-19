# خطة التطوير المصحّحة لـ ScanFlow Studio (نسخة المشروع الشخصي — V2)

> **الغرض من هذا الملف:** مراجعة وتصحيح تقرير `PROJECT_RECOMMENDATIONS.md` (120 توصية)، وتنقيته من تضخيم مشاريع الشركات (Enterprise / Public SaaS)، مع دمج الأفكار العملية الناقصة من خطة `v3.2` (`implementation_plan.md`) ومطابقة كل نقطة مباشرة مع الشيفرة الحالية للمشروع.

---

## 1) تقييم صريح لتقرير `PROJECT_RECOMMENDATIONS.md` الأصلي

التقرير الأصلي فيه **نقاط ذهبية حقيقية** كشفها من قراءة الكود (بحال crash مؤكد فـ `/api/capture` وخطر ضياع `.vault_key`)، ولكن فيه **4 مشاكل أساسية** لأن كاتبه تعامل مع المشروع بحال SaaS عمومي غادي ينطلق للجمهور وبقالب مضبوط بالضبط على **10 توصيات × 12 محور = 120 توصية**:

1. **تضخيم أمني غير واقعي لمشروع محلي لمستخدم واحد (`127.0.0.1`):**
   - حطّ مصادقة API وفصل صلاحيات RBAC (`SEC-03/04`) وحماية OWASP SSRF/DNS-rebinding (`SEC-05`) كـ **P0/P1**، بينما التطبيق خدام غير على جهازك الشخصي. بمجرد ما نرجّعو CORS مضبوط على `localhost` و`chrome-extension://` (`SEC-02`)، أغلب هاد المخاطر كتولي نظرية.
   - اقترح تقييد `<all_urls>` فـ `webtoon-snap` (`FE-05`)، وهادشي **غادي يضرّك فعلياً** حيت انت كتدخل لمواقع مانهوا جديدة ومتغيرة وخاص الإضافة تخدم على أي موقع بلا إعداد يدوي كل مرة.
   - حطّ تغيير خوارزمية التشفير فـ `vault.py` (`SEC-09`) كـ **P0 عاجل**. تقنياً صحيح أن تكرار 4 KB keystream ماشي تشفير عسكري، لكن حسب `note.txt` الهدف هو غير منع التصفح العشوائي فـ PC (*«باش تا واحد ما يشوفهم فـ PC»*). الخطر الحقيقي الـ **P0** فـ `vault.py` هو **`DATA-02`** (أن الكود كينشئ مفتاح جديد بصمت إلا ضاع `.vault_key` وكيخلي الفصول القديمة ما تتحلّش).
2. **أشياء قال عليها "ميزة جديدة" وهي ديجا موجودة فالمشروع:**
   - `UX-07` (اختصارات لوحة المفاتيح): ديجا كاينة فـ `StudioSpace.tsx:266` (`J/K`, `A`, `S`, `F`, `N/P`, `+/-`, `Space`, `Esc`) — خاص غير نافذة `?` صغيرة باش تتفكرها.
   - `UX-08` (حفظ آخر موضع قراءة): ديجا كاينة (`scanflow_lecture_progress` فـ `StudioSpace.tsx:117,990` ورفّ **«Reprendre la lecture»** فـ `LibrarySpace.tsx:1215`).
   - `FEAT-08` (مقارنة الصورة قبل/بعد): ديجا كاينة عبر `SplitCurtainViewer.tsx` (`StudioSpace.tsx:1300,1602`) + الضغط المطول على `Space`.
3. **حشو Enterprise ما عندوش فائدة لمشروع شخصي:**
   - GitHub Actions CI (`TEST-02`) والمشروع أصلاً بلا Git ولا GitHub، API versioning `/api/v1` (`API-10`)، توليد OpenAPI clients (`API-04/TEST-04`)، تدقيق قارئات الشاشة WCAG (`FE-07`)، Virtualization لقائمة فيها ~17 سلسلة (`FE-09`)، نظام i18n كامل (`FE-10`)، سجل حقوق الملكية والتراخيص (`SCR-10`)، حزم التوزيع Portable وتصدير بين الأجهزة (`OPS-10/FEAT-10`)، وLiveness/Readiness بأسلوب Kubernetes (`TEST-09`).
4. **أهم ألم يومي عندك كان ناقص فالتقرير الأصلي (وغطّاته خطة `implementation_plan.md` أحسن):**
   - فحص وإصلاح **جميع المواقع** فعلياً (`Browse → Chapters → Extract → Download`) مع شاشة **Sites Health**.
   - تسريع اكتشاف **Cloudflare** (≤ 6 ثواني بدل ~22 ثانية) + **Cache لفصول الإضافة (6 ساعات)** باش ما تبقاش تعاود تفتح CAPTCHA كل مرة.
   - فحص إصدار الإضافة (`SCANFLOW_PONG {version}`) باش تعرف فوراً واش خاص Reload لـ Chrome.
   - **Settings موحدة** فيها تبديل سريع بين **Turbo (1.8B Q4_K_M)** و **Qualité (7B Q4_K_M)**، مدة الحذف، وحالة Drive.
   - حذف **Demo mode** بالكامل (~850 سطر ميت فـ `demoData.ts` و`api.ts`) + تهيئة **Git محلي** قبل أي تعديل كبير.

---

## 2) فرز التوصيات الـ 120 الأصلية (شنو يبقى، شنو يتنزل، وشنو يتلغى)

| التصنيف | التوصيات من التقرير الأصلي | السبب / التعديل لمشروع شخصي |
|---|---|---|
| **✅ صحيح وعاجل (P0 — إصلاح فوري)** | `SEC-01`, `DATA-02`, `SEC-08`, `SEC-02`, `SEC-10` | **أعطال/مخاطر حقيقية مثبتة بالكود:**<br>• `routers/captures.py:48` يقرا `payload.source_url` غير موجود فـ `core/models.py:9-18` (Crash!).<br>• `vault.py:48-55` يعاود ينشئ `.vault_key` بصمت إلا تلف/ضاع.<br>• `client_secret_*.json` محطوط فالجذر بلا `.gitignore`.<br>• `scraper_bridge.py:55-61` رجع فيه `allow_origins=["*"]` مع `allow_credentials=True`.<br>• `vault.py:291,310,322` كيستعمل `startswith` بدل `is_relative_to`. |
| **✅ صحيح ومهم (P1/P2 — مدمج فالخطة)** | `UX-01`, `UX-02`, `UX-03`, `UX-04`, `UX-06`, `API-03`, `API-06`, `DATA-03`, `DATA-04`, `DATA-06`, `DATA-10`, `JOB-02`, `JOB-05`, `JOB-06`, `JOB-09`, `OCR-07`, `OCR-08`, `TR-03`, `TR-05`, `TR-07`, `TR-09`, `SCR-01`, `SCR-05`, `SCR-06`, `SCR-08`, `FE-01`, `FE-02`, `FE-04`, `TEST-01`, `TEST-03`, `OPS-02`, `OPS-04`, `OPS-05`, `OPS-06`, `FEAT-03` | مشاكل عملية كتأثر مباشرة على راحتك اليومية: فصل خطأ الـ API عن "المكتبة فارغة"، حذف التحويل الصامت للـ Demo، حماية تعديلاتك اليدوية للفقاعات، مراجعة auto-glossary قبل الحفظ، إصلاح `max(req.workers, total_slots)` فـ `pipeline_runtime.py:758`، natural sort فـ `ocr_engine.py:431` و`smart_stitcher.py:248`، جعل purge بعد 3 أيام قابل للضبط، توحيد `.bat` وإكمال `requirements.txt`. |
| **🔁 ديجا كاين فالمشروع (رصد ناقص فالأصلي)** | `UX-07`, `UX-08`, `FEAT-08` | **موجودة بالفعل:** اختصارات الكيبورد (`StudioSpace.tsx:266`)، حفظ موضع القراءة ورفّ «Reprendre la lecture» (`StudioSpace.tsx:990`, `LibrarySpace.tsx:1215`)، و`SplitCurtainViewer` (`StudioSpace.tsx:1300`). يكفي إضافة نافذة `?` صغيرة للاختصارات فقط. |
| **⚠️ صحيح تقنياً لكن مبالغ فالأولوية (P3 اختياري لاحقاً)** | `SEC-09`, `DATA-01`, `DATA-05`, `DATA-07`, `DATA-08`, `DATA-09`, `API-01`, `API-02`, `API-05`, `API-07`, `API-08`, `API-09`, `JOB-01`, `JOB-03`, `JOB-04`, `JOB-07`, `JOB-08`, `JOB-10`, `OCR-01`..`06`, `OCR-09`, `OCR-10`, `TR-02`, `TR-04`, `TR-06`, `TR-08`, `TR-10`, `SCR-02`, `SCR-03`, `SCR-04`, `SCR-07`, `SCR-09`, `UX-05`, `UX-09`, `UX-10`, `FE-03`, `FE-06`, `FE-08`, `TEST-05`, `TEST-06`, `TEST-07`, `TEST-10`, `OPS-01`, `OPS-03`, `OPS-07`, `OPS-08`, `OPS-09`, `FEAT-01`, `FEAT-02`, `FEAT-04`, `FEAT-05`, `FEAT-06`, `FEAT-07`, `FEAT-09` | أشياء مزيانة على المدى البعيد لكن ما تستحقش توقف بيها التطوير دابا (مثلاً: `SFLW_V2` بـ AES-GCM للفصول الجديدة فقط بلا ترحيل إجباري للقديم؛ SQLite للفهارس غير إلا حسّيتي ببطء؛ `README` مختصر لصفحة وحدة كمرجع شخصي فقط؛ تحسينات Dataset/Review Queue وقتما تحتاجها). |
| **❌ ملغي لمشروع شخصي (Enterprise Bloat / يضرّك)** | `SEC-03`, `SEC-04`, `SEC-05`, `SEC-06`, `SEC-07`, `FE-05`, `API-04`, `API-10`, `SCR-10`, `FE-07`, `FE-09`, `FE-10`, `TEST-02`, `TEST-04`, `TEST-08`, `TEST-09`, `OPS-10`, `FEAT-10` | تكلفة عالية وفائدة شبه منعدمة لمستخدم واحد محلي: auth/RBAC، OWASP SSRF، تقييد `<all_urls>` فالإضافة (كيكسر التقاط المواقع الجديدة!)، GitHub CI، `/api/v1`، OpenAPI codegen، WCAG screen-readers، i18n، virtualization، Kubernetes probes، ترخيص المحتوى، وحزم توزيع عمومية. |

---

## 3) خطة العمل المصحّحة والعملية (25 مهمة مركّزة بدل 120)

الخطة مدمجة بين **التصحيحات الحقيقية من التقرير الأصلي** + **رؤية `v3.2` من `implementation_plan.md`**، ومرتبة حسب الأثر الفعلي على استعمالك اليومي.

---

### Phase 0 — الأمان الأساسي وإصلاح الأعطال الفورية (~30 دقيقة — P0)

> **الهدف:** سدّ الأعطال المؤكدة وحماية بياناتك قبل أي تعديل كبير.

1. **`FIX-01` — إصلاح crash `/api/capture` (`routers/captures.py:48`)**
   - المشكل: `if payload.source_url:` كيطيح بـ `AttributeError` حيت `CapturePayload` فـ `core/models.py:9-18` فيه غير `url`.
   - الحل: زيد `source_url: str = ""` (اختياري) فـ `CapturePayload` واستعمل `payload.source_url or payload.url`.
2. **`FIX-02` — منع تدمير مفتاح الخزنة بصمت (`vault.py:48-55`)**
   - المشكل: `_get_vault_key()` إلا ما لقاش `data/.vault_key` أو كان ناقص كينشئ مفتاح جديد مباشرة، وهادشي كيخلي كل `.sflow` والـ JSONs القديمة مستحيلة الفتح.
   - الحل: قبل إنشاء مفتاح جديد، تحقق واش كاين أي ملف `.sflow` أو `_sflow_locked` فـ `data/captures/`. إلا لقيتيهم والمفتاح ناقص/تالف → أوقف العملية برسالة واضحة بدل استبدال المفتاح. وزيد أمر/زر بسيط يأخذ نسخة احتياطية من `.vault_key` لمكان آمن.
3. **`FIX-03` — تهيئة Git محلي + `.gitignore`**
   - المشكل: ما كاينش `.git` حالياً، يعني أي خطأ فـ refactor ما تقدرش ترجع عليه بسهولة.
   - الحل: `git init` + `.gitignore` يستثني `data/`, `models/`, `models_ov/`, `ocr-env/`, `node_modules/`, `frontend/dist/`, `output/`, `client_secret_*.json`, `.vault_key`, `*.sflow`, `tm_cache.json` + commit أول `baseline-v3.1`.
4. **`FIX-04` — نقل `client_secret_*.json` من الجذر إلى `data/`**
   - `gdrive_sync.find_credentials_path()` ديجا كيقلب فـ `data/`؛ نخرجوه من الجذر باش يكون مستثنى تلقائياً من Git والنسخ.
5. **`FIX-05` — تضييق CORS فـ `scraper_bridge.py:55-61`**
   - رجّع `allow_origins` لـ `http://127.0.0.1:8000`, `http://localhost:8000`, `http://127.0.0.1:3000`, `http://localhost:3000` + `allow_origin_regex=r"^chrome-extension://.*$"` (باش حتى موقع عشوائي كتزورو فـ Chrome ما يقدرش يبعث طلبات لسيرفرك المحلي).
6. **`FIX-06` — إصلاح فحص المسار فـ `vault.py:291,310,322`**
   - استبدل `str(dest).startswith(str(chapter_dir.resolve()))` بـ `dest.is_relative_to(chapter_dir.resolve())` (إصلاح بـ 3 أسطر كيمنع path traversal فـ Windows).

---

### Phase 1 — استقرار المواقع + Cloudflare والإضافة (الأولوية #1 يومياً — P1)

> **الهدف:** كل موقع عندك يتجرب ويتصلح، وCloudflare يخدم بسلاسة وبدون ما يعذبك كل مرة.

7. **`SITE-01` — أداة فحص جميع المواقع (`sites/health.py` + `scripts/audit_sites.py` + `/api/sites/health`)**
   - تختبر أوتوماتيكياً كل موقع عبر 4 مراحل: `Browse → Chapters → Extract → Download 1 image` وتخزن النتيجة فـ `data/site_health.json` (`ok | cf | fail`, عدد النتائج، الوقت، السبب).
   - شاشة صغيرة **Sites Health** فالواجهة مع زر **«Re-tester»** باش تشوف بلمحة عين أي موقع طاح أو تبدل HTML ديالو.
8. **`SITE-02` — توحيد `SiteAdapter` فـ `sites/__init__.py`**
   - بدل تكرار `if "comix.li" in host` فـ 4 ملفات، نجمعو كل موقع فـ adapter واحد (`search`, `browse`, `list_chapters`, `extract_images`, `needs_browser_session`) ونخليو `routers/catalog.py` غير ينسّق.
9. **`SITE-03` — Cloudflare Fast-Fail + Timeout صارم لـ Playwright + حالة كل مصدر فالبحث**
   - حالياً Playwright كيضيع ~22 ثانية قبل ما يرجّع 0 فصول لمواقع CF. نضيف `detect_cloudflare()` (403/503 + `cf-chl` / Turnstile) باش يرجع `cloudflare_blocked=True` فـ **≤ 6 ثواني**، مع timeout شامل على Playwright (`SCR-01`) وإظهار حالة كل موقع فنتائج البحث (`SCR-05`) باش تعرف أي موقع فشل.
10. **`SITE-04` — Cache لفصول الإضافة لمدة 6 ساعات (`core/ext_cache.py`)**
    - ملي `webtoon-snap` تجيب الفصول بعد ما تدوز CAPTCHA مرة وحدة، الـ backend يخزنها فـ `data/cache/chapters/<hash>.json` (TTL 6h) → الفتحة الجاية لنفس السلسلة كتعرض الفصول **فوراً بلا CAPTCHA وبلا فتح تبويب جديد**.
11. **`SITE-05` — ترقية `webtoon-snap` إلى v2.1 (عام لكل المواقع + Handshake إصدار)**
    - تعميم منطق `comix.li` على **أي موقع** فيه CF: تبويب مرئي غير إلا تكتشف CAPTCHA، وإلا تبويب في الخلفية؛ تعميم pagination `?page=N`.
    - إضافة `SCANFLOW_PONG {version}`: إلا كانت الإضافة قديمة فـ Chrome، الواجهة كتعلمك مباشرة «Reload WebtoonSnap».
    - *(نحافظو على `<all_urls>` كما هو لأنك كتحتاج الإضافة على أي موقع جديد بلا حواجز).*
12. **`SITE-06` — تحسين نافذة الفصول (`SeriesChaptersModal.tsx`)**
    - بحث داخل الفصول، اختيار مدى سريع (**`1-20`**)، خيار **«Masquer déjà importés»** (مقارنة بالـ URL لمنع التكرار `SCR-08`)، وعرض واضح لحالة الإضافة/CAPTCHA.

---

### Phase 2 — موثوقية الـ Pipeline، حماية التعديلات، وSettings موحدة (P1/P2)

> **الهدف:** تحكم كامل من الواجهة بدون تعديل ملفات `.bat`، حماية خدمتك اليدوية، وإصلاح عيوب الـ pipeline والبيانات.

13. **`PIPE-01` — صفحة `SettingsSpace.tsx` + `GET/PUT /api/settings` (`data/settings.json`)**
    - **LLM Profile Toggle:** تبديل بين **Turbo (`1.8B Q4_K_M`, 6 slots)** و **Qualité (`7B Q4_K_M`, 3 slots)**.
    - **سياسة الحذف التلقائي (`PURGE_AFTER_SECONDS`):** بدل 3 أيام hardcoded فـ `core/pipeline_runtime.py:414`، تولي قابلة للضبط (أو معطلة افتراضياً حتى تفعلها) + عرض مساحة `data/captures/` + زر **Purger** مع معاينة شنو غادي يتمسح (`DATA-10`, `UX-06`).
    - **Google Drive:** نقل زر «Connecter Drive» من شريط Library إلى Settings (ونخليو غير badge صغير `Drive ✓` فـ Library) + استبدال `alert()` بـ Toasts نقيين.
14. **`PIPE-02` — حماية تعديلاتك اليدوية + مراجعة Auto-Glossary**
    - فـ `BubbleEditorView` / `update_capture_bubbles`: وسم الفقاعات المعدّلة يدوياً (`edited_by: "user"`) باش إعادة تشغيل Translate أو OCR ما تمسحش تصحيحاتك إلا إلا اخترت ذلك (`TR-07`).
    - فـ `routers/glossaries.py:89` (`/auto`): إرجاع المصطلحات المقترحة كمسودة للمراجعة (قبول/رفض) قبل الحفظ فـ `glossary.json` (`TR-05`).
    - إضافة عدّاد وفلتر للفقاعات المعلمة `needs_review` (`UX-03`) ومؤشر «تعديلات غير محفوظة» (`UX-04`) + نافذة `?` تعرض اختصارات الكيبورد الموجودة أصلاً.
15. **`PIPE-03` — إصلاح الـ Jobs والـ Concurrency**
    - `core/pipeline_runtime.py:758`: تغيير `max(req.workers, total_slots)` إلى `min(req.workers, total_slots)` باش ما يفوتش الحد اللي طلبتي (`JOB-06`).
    - تمرير cancellation token حقيقي لـ OCR/LLM باش زر **Cancel** يوقف المهام الجديدة والـ futures بسرعة (`JOB-05`).
    - عدم بلع أخطاء `save_jobs_state` (`JOB-02`)، وعمل snapshot آمن للـ job dict تحت lock قبل إرساله عبر SSE (`JOB-09`).
16. **`PIPE-04` — سلامة التخزين والترتيب الطبيعي للصفحات**
    - **Natural Sort** (`1, 2, ..., 10` بدل `1, 10, 2`) فـ `ocr_engine.py:431` و`smart_stitcher.py:248` (`OCR-07`).
    - التحقق من جميع entries داخل `chapter_vault.sflow` قبل حذف الصور المنفصلة فـ `pack_chapter_vault` (`DATA-03`)، وعدم حذف الصور الخام قبل نجاح حفظ OCR (`OCR-08`).
    - توحيد `atomic_write_json` فدالة واحدة (`DATA-04`)، وتوحيد استعمال per-folder lock (`DATA-06`)، والتمييز بين «ملف غير موجود» و«ملف تالف/مفتاح غلط» (`API-06`).
    - فحص ترقيم دفعات الترجمة فـ `parse_numbered_batch` (`TR-03`): إعادة طلب العناصر المفقودة بدل إزاحة الترجمة لفقاعة أخرى.
17. **`PIPE-05` — توحيد قاموس اللغات (Backend + Frontend)**
    - ملف واحد `frontend/src/utils/lang.ts` + `LangEnum` واحد فـ `core/models.py` (بدل 3 تسميات متعارضة: `KR/ZH/EN` و`korean/ch/en` و`kr/cn/en` اللي كانت كترجع بصمت للـ default `kr`).
18. **`PIPE-06` — حذف Demo Mode نهائياً + فصل خطأ السيرفر عن «المكتبة فارغة»**
    - إصلاح `fetchCaptures()` فـ `frontend/src/services/api.ts:99-111` باش يرجع حالة `error` واضحة مع زر Retry إلا كان الـ backend طافي (بدل `[]` اللي كتبان كأن مكتبتك تمسحات! `UX-01`).
    - حذف `fetchCaptureDetail` fallback (`api.ts:163: isDemoActive = true`) وكل كود Demo الميت (`demoData.ts` 652 سطر + `demoTypesetter.ts` + 23 فرع `isDemoActive` فـ `api.ts`).
19. **`PIPE-07` — توحيد الـ Launcher وإصلاح البيئة والـ Cache**
    - دمج 3 ملفات `.bat` (`start_studio.bat`, `start_studio_1.8b.bat`, `start_studio_7b.bat`) فملف واحد `start_studio.bat` يقبل `turbo | quality | q8` وflag `--dev` للـ auto-reload (وبلا reload افتراضياً للاستعمال اليومي `OPS-05`)، ويقتل العملية القديمة **حسب Port 8000 (PID)** عبر `netstat -ano` بدل `CommandLine`.
    - نقل `tm_cache.json` (1.66 MB فالجذر) إلى `data/cache/tm_cache.json` مع تضمين اسم الموديل فمفتاح الـ cache باش تبديل `1.8B ↔ 7B` ما يخلطش النتائج (`TR-09`).
    - إكمال `requirements.txt` بـ `google-api-python-client`, `google-auth-httplib2`, `google-auth-oauthlib`, `pytest`, `pytest-asyncio`.

---

### Phase 3 — تنظيم الكود، اختبارات محلية خفيفة، والتنظيف (P2/P3)

> **الهدف:** كود ساهل فالصيانة والتطوير المستقبلي بلا تعقيد زايد.

20. **`CLEAN-01` — تقسيم الملفات الضخمة تدريجياً (بدون تغيير السلوك)**
    - **Backend:**
      - `core/pipeline_runtime.py` (995 سطر) → `core/pipeline/{ocr_stage,translate_stage,typeset_stage,streaming,progress}.py`.
      - فصل كود benchmark من `translator.py` (1121 سطر) إلى `benchmarks/bench_translate.py`.
    - **Frontend:**
      - `StudioSpace.tsx` (1628 سطر) → `studio/{StudioSpace,PipelineBar,LectureView,WebtoonView,GridView,SingleView}.tsx`.
      - `LibrarySpace.tsx` (1430 سطر) → `library/{LibrarySpace,SeriesGrid,SeriesDetail,RemoteChapters,ContinueShelf}.tsx`.
      - `services/api.ts` (1078 سطر) → `services/{http,captures,catalog,pipeline,gdrive,glossary,settings}.ts`.
      - `App.tsx` (1038 سطر) → استخراج `hooks/{useJobs,useCaptures,useToasts,useHealth}.ts` + تبسيط التنقل (إدخال `Discover` داخل `Catalogue` مع إبقاء `/tagged` و`/discover` كـ aliases).
21. **`CLEAN-02` — اختبارات محلية سريعة ومفيدة فقط (بلا CI)**
    - **Python (`pytest`):** اختبار `/api/capture` (وغيره من endpoints الحساسة)، `vault.py` (round-trip + منع تدمير `.vault_key` + `is_relative_to`)، `sites/` على HTML fixtures محفوظة محلياً، وحراس `translator.py` (leak/bleed/SFX).
    - **Frontend (`vitest`):** إضافة `"test": "vitest run"` فـ `package.json` لتشغيل `grouping.test.ts` الموجود أصلاً.
22. **`CLEAN-03` — تنظيف الملفات والتبعيات الميتة (عبر `_trash/` أولاً)**
    - حذف التبعيات غير المستعملة من `frontend/package.json` (`@google/genai`, `dotenv`, والتحقق من `express`)، وتصحيح الاسم من `"react-example"` إلى `"scanflow-studio"`.
    - نقل `auto-collector` إلى تبويب داخل `DatasetSpace` ثم إزالة `frontend2/` القديم.
    - نقل المخلفات القديمة (`scanflow-studio.zip` 7.7 MB، `archive/`، `output/`) إلى `_trash/` حتى تتأكد أنك ما محتاجهاش قبل المسح النهائي.

---

### إضافات اختيارية للمستقبل فقط (Optional P3 — ديرها غير إلا احتجتيها)

23. **`OPT-01` — تشفير `SFLW_V2` بـ AES-GCM / ChaCha20 للفصول الجديدة فقط**
    - باستعمال مكتبة `cryptography` للكتابة الجديدة مع إبقاء قراءة `SFLW_V1` شغالة (صفر مخاطرة على الفصول القديمة المخزنة).
24. **`OPT-02` — `README.md` شخصي مختصر (صفحة واحدة)**
    - أوامر التشغيل (`turbo`/`quality`/`dev`)، مسار `.vault_key` وطريقة نسخه، وحل المشاكل الشائعة (port 8000 / `llama-server` / reload الإضافة).
25. **`OPT-03` — أدوات متقدمة للـ Dataset والمراجعة الجماعية**
    - تعديل قصّ الفقاعات قبل الحفظ فالـ dataset (`OCR-09`) + ربط تصحيحات `BubbleEditorView` تلقائياً بـ dataset (`FEAT-04`) + شاشة مراجعة جماعية للفقاعات المشكوك فيها عبر عدة فصول (`UX-10` / `FEAT-05`) — مفيدة غير إلا كنتي خدام فعلياً على تدريب/تحسين موديلاتك.

---

## 4) مقارنة سريعة: التقرير الأصلي vs التقرير المصحّح

| المعيار | `PROJECT_RECOMMENDATIONS.md` الأصلي | `PROJECT_RECOMMENDATIONS_V2.md` (هذا الملف) |
|---|---|---|
| **عدد المهام** | 120 توصية (قالب جامد 10×12) | **22 مهمة أساسية + 3 اختيارية** |
| **السياق المستهدف** | مشروع عمومي / Enterprise SaaS | **تطبيق Windows شخصي محلي (`127.0.0.1`)** |
| **دقة الجرد** | اعتبر 3 ميزات موجودة "جديدة" (`UX-07/08`, `FEAT-08`) | **مُتحقق منه سطراً بسطر على الكود الحالي** |
| **الأولوية #1** | Auth/RBAC + SSRF + إعادة تشفير فوري + GitHub CI | **إصلاح crash + حماية `.vault_key` + `git init` + إصلاح جميع المواقع وCloudflare** |
| **توافق مع الإضافة** | اقترح حذف `<all_urls>` (كيخرب التقاط المواقع الجديدة) | **تعميم الإضافة + Cache 6 ساعات + فحص الإصدار** |

---

## 5) قرارات سريعة قبل بدء التنفيذ

إلا بغيتي نبدو فالتنفيذ، يكفي تأكد لي هاد 3 نقاط:
1. **Demo Mode:** موافق نحذفوه كامل (~850 سطر ميت)؟ *(موصى به: نعم)*
2. **`frontend2/` (`auto-collector`):** نخليوه حتى Phase 3 وننقلو `auto-collector` لـ React (`DatasetSpace`) قبل ما نحيدوه؟ *(موصى به: نعم)*
3. **لائحة المواقع المهمة عندك فـ Phase 1:** واش اللائحة هي (`comix.li`, `vortexscans`, `webtoons`, `naver`, `mangadex`, `hentai20`, `asurascans`, `roliascan`, `arabshentai`, `mihumh`) ولا كاين شي موقع آخر بغيتي نزيدوه؟
