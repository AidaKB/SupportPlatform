# FF360 Support

بک‌اند پورتال پشتیبانی FieldFlow360. تا اینجا روزهای ۱ تا ۹ پیاده شده‌اند: ورود و دعوت، توزیع‌کننده و تیم، ساعات کاری و انتساب مشتری، popup کمک، هستهٔ تیکت و چت، بورد و انتقال، شماره و تماس، تلفن یکپارچهٔ FieldFlow360، تماس ناشناس، تقویم کارشناس و رزرو جلسه.

نقش‌ها ثابت‌اند: `ff360_admin`، `ff360_agent`، `distributor_admin`، `distributor_agent`. هر توزیع‌کننده فقط دادهٔ خودش را می‌بیند. FieldFlow360 یک توزیع‌کننده نیست؛ مالک تیکت وقتی `null` است یعنی FieldFlow360 مسئول آن است.

## اجرای محلی

Python 3.12، Django REST Framework و PostgreSQL. Docker Desktop را باز کنید و از پوشهٔ پروژه اجرا کنید.

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) {
    .\.venv\Scripts\python.exe -c "from pathlib import Path; import secrets; example = Path('.env.example').read_text(); Path('.env').write_text(example.replace('POSTGRES_PASSWORD=', 'POSTGRES_PASSWORD=' + secrets.token_urlsafe(32)))"
}
docker compose up -d --wait postgres redis
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py test
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

در محیط عملیاتی `DEBUG` خاموش است و `runserver` حلقهٔ زمان‌بند را راه نمی‌اندازد. کنار فرایند وب، این دستور را همیشه روشن نگه دارید:

```powershell
.\.venv\Scripts\python.exe manage.py run_scheduler
```

برای یک اجرای دستی: `.\.venv\Scripts\python.exe manage.py run_scheduler --once`

PostgreSQL 17 روی `127.0.0.1:5433` بالا می‌آید. نام پیش‌فرض دیتابیس `ff360_support` است. مقادیر `POSTGRES_*` را می‌توان در `.env` عوض کرد. کاربر دیتابیس باید بتواند دیتابیس تست Django را بسازد.

در حالت `DEBUG`، Swagger روی `http://127.0.0.1:8000/api/docs/` است. Redis روی `127.0.0.1:6379` پیام زندهٔ چت را بین popup و صفحهٔ کارشناس جابه‌جا می‌کند. اگر `AWS_ACCESS_KEY_ID` و `AWS_SECRET_ACCESS_KEY` در `.env` باشند، ایمیل با Amazon SES فرستاده می‌شود. وگرنه متن ایمیل در ترمینال `runserver` چاپ می‌شود. مبدأ لینک‌ها با `FF360_PORTAL_ORIGIN` تنظیم می‌شود و پیش‌فرضش `http://127.0.0.1:8000` است. فایل‌های تیکت زیر `media/` ذخیره می‌شوند.

برای مدیر محلی:

```powershell
.\.venv\Scripts\python.exe manage.py create_test_admin
```

این دستور فقط در `DEBUG` کار می‌کند و حساب `admin03@example.test` را می‌سازد. اگر این ایمیل وجود داشته باشد، دوباره ساخته نمی‌شود.

## نشست کارمندان

مسیرهای پورتال با کوکی نشست کار می‌کنند. `GET /api/auth/csrf/` را بزنید و مقدار `csrf_token` را در هدر `X-CSRFToken` درخواست‌های `POST`، `PATCH` و `DELETE` بفرستید. بعد از ورود، توکن CSRF عوض می‌شود. Swagger این هدر را از کوکی جاری می‌خواند.

| روش و مسیر | کاربرد |
|---|---|
| `GET /api/auth/csrf/` | ساخت توکن CSRF |
| `POST /api/auth/login/` | `email`، `password`، و `next` اختیاری برای مسیر داخلی |
| `GET /api/auth/me/` | حساب و نقش نشست فعلی |
| `POST /api/auth/logout/` | خروج و ثبت Offline |
| `POST /api/auth/invitations/` | دعوت با `email`، `role` و `full_name` اختیاری. مدیر FF360 برای توزیع‌کننده `distributor_id` می‌فرستد |
| `POST /api/auth/invitations/<id>/resend/` | لینک تازه؛ لینک قبلی باطل می‌شود |
| `GET /api/auth/setup/<token>/` | ایمیل ثابت و نام اولیهٔ دعوت |
| `POST /api/auth/setup/<token>/` | `full_name`، `password`، `repeat_password` |
| `POST /api/auth/password/forgot/` | درخواست بازیابی؛ پاسخ برای ایمیل شناخته و ناشناس یکسان است |
| `GET /api/auth/password/reset/<id>/<token>/` | بررسی لینک بازیابی |
| `POST /api/auth/password/reset/<id>/<token>/` | رمز تازه و ورود |
| `POST /api/auth/password/change/` | `current_password`، `password`، `repeat_password` |

رمز حداقل ۸ کاراکتر است و باید حرف و عدد داشته باشد. بعد از ۵ ورود اشتباه، همان ایمیل ۱۵ دقیقه قفل می‌شود. دعوت ۷ روز اعتبار دارد. لینک بازیابی ۱ ساعت است. نشست بیکار بعد از ۱۲ ساعت تمام می‌شود.

## توزیع‌کننده و تیم

همهٔ این مسیرها زیر `/api/` هستند و به نشست کارمند نیاز دارند.

| روش و مسیر | چه کسی | کاربرد |
|---|---|---|
| `GET /api/distributors/` | مدیر FF360 | فهرست شرکت‌ها |
| `POST /api/distributors/` | مدیر FF360 | ساخت شرکت و دعوت مالک در یک مرحله. `name`، `time_zone`، `owner_full_name`، `owner_email` |
| `GET /api/distributors/<id>/` | مدیر FF360 | جزئیات شرکت |
| `PATCH /api/distributors/<id>/` | مدیر FF360 | نام، نشانی، تلفن، منطقهٔ زمانی و ساعات |
| `PATCH /api/distributors/<id>/status/` | مدیر FF360 | `{"is_active": false}` شرکت را می‌بندد |
| `GET /api/distributors/<id>/tickets/` | مدیر FF360 | تیکت‌هایی که مبدأشان همان شرکت است |
| `GET /api/team/` | هر کارمند | تیم خودش |
| `GET /api/distributors/<id>/team/` | مدیر FF360 یا اعضای همان شرکت | تیم آن شرکت |
| `PATCH /api/team/members/<id>/` | مدیر همان تیم | `role`، `is_active` یا `booking_enabled` |
| `PATCH /api/team/invitations/<id>/` | مدیر همان تیم | تغییر دعوت منتظر |
| `PATCH /api/distributors/<id>/team/members/<id>/` | مدیر FF360 یا مدیر همان شرکت | همان تغییر عضو |
| `PATCH /api/distributors/<id>/team/invitations/<id>/` | مدیر FF360 یا مدیر همان شرکت | همان تغییر دعوت |

نمونهٔ ساخت شرکت:

```json
{
  "name": "Prairie QA",
  "time_zone": "America/Chicago",
  "owner_full_name": "Tom Hayes",
  "owner_email": "tom.qa@example.test"
}
```

پیش‌فرض ساعات شرکت تازه، دوشنبه تا جمعه `07:00` تا `17:00` است. آخر هفته خالی است. `booking_enabled` به‌تنهایی کسی را قابل رزرو نمی‌کند؛ تقویم هم باید وصل باشد.

## ساعات کاری

برای شرکت خود کاربر از `/api/hours/` استفاده کنید. برای FieldFlow360 از `/api/fieldflow360/hours/` و برای یک شرکت مشخص از `/api/distributors/<id>/hours/`.

| روش | کاربرد |
|---|---|
| `GET` | برنامه، روزهای تعطیل و وضعیت باز یا بسته. `customer_time_zone` اختیاری است |
| `PATCH` | `open_24_7`، `time_zone` یا `opening_hours`. هر هفت روز `mon` تا `sun` لازم است |
| `POST .../copy/` | `{"from_day":"mon","to_days":["tue","wed"]}` |
| `POST .../closed-days/` | `{"date":"2026-12-25","reason":"Christmas"}` |
| `DELETE .../closed-days/<id>/` | حذف همان روز تعطیل |

مدیر توزیع‌کننده ساعات شرکت خودش را عوض می‌کند. کارشناس فقط می‌خواند. ساعات FieldFlow360 را فقط مدیر FF360 عوض می‌کند و پیش‌فرضش همیشه باز است. خاموش کردن `open_24_7` برنامهٔ قبلی را برمی‌گرداند. بازه‌های هم‌پوشان و بازه‌ای که پایانش قبل از شروع باشد رد می‌شوند.

## مشتری‌ها

سازمان‌های CMS و Tile Design فعلاً به‌صورت محلی ذخیره می‌شوند. قرارداد زندهٔ میزبان هنوز مشخص نیست.

| روش و مسیر | چه کسی | کاربرد |
|---|---|---|
| `GET /api/customers/` | کارمند مجاز | فهرست. فیلتر: `search`، `distributor`، `product`، `no_distributor`، `page`، `page_size` |
| `GET /api/customers/<id>/` | کارمند مجاز | یک سازمان |
| `PATCH /api/customers/<id>/` | مدیر FF360 | `{"distributor_id": 4}` یا `null` |
| `POST /api/customers/assign/` | مدیر FF360 | `customer_ids` و `distributor_id` |
| `POST /api/customers/` | مدیر FF360، فقط `DEBUG` | ساخت سازمان محلی برای تست |

توزیع‌کننده و کارشناسش فقط سازمان‌های خودشان را می‌بینند و نمی‌توانند انتساب را عوض کنند. عوض شدن توزیع‌کننده، مالک تیکت‌های قبلی را جابه‌جا نمی‌کند.

## Help

مشتری وارد پورتال کارمندان نمی‌شود. درخواست‌های Help هدر `X-Help-Token` می‌خواهند. این توکن قرارداد نهایی CMS نیست؛ برای تست محلی مدیر FF360 آن را می‌سازد.

| روش و مسیر | کاربرد |
|---|---|
| `GET /api/help/fallback/` | شماره و ایمیل FieldFlow360 اگر popup تا ۸ ثانیه نیاید. ورود لازم ندارد |
| `GET /api/help/` | صفحهٔ اول popup: شخص، کارت‌ها، وضعیت باز یا بسته، ادامهٔ گفتگو |
| `GET /api/help/how/?side=distributor` | روش‌های گفتگو. `side` برابر `distributor` یا `ff360` |
| `PATCH /api/help/default/` | `side` و `save_for_organization`. تیک روشن، پیش‌فرض کل سازمان است |
| `DELETE /api/help/default/` | برداشتن پیش‌فرض سازمان |
| `GET /api/help/conversations/` | گفتگوهای همان شخص |
| `GET /api/help/conversations/<id>/` | یک گفتگو با پیام‌ها |
| `POST /api/help/conversations/` | شروع چت. `side` و `body` |
| `POST /api/help/conversations/<id>/messages/` | ادامهٔ پیام. `client_id` اختیاری جلوی تکرار پیام آفلاین را می‌گیرد |
| `POST /api/help/conversations/<id>/rating/` | `{"rating":"yes"}` یا `no` بعد از حل شدن |
| `POST /api/help/conversations/<id>/popup/` | `{"open": false}` برای بستن popup |
| `GET /api/help/files/<id>/` | دانلود فایل همان مشتری |
| `POST /api/help/debug/people/` | ساخت شخص محلی. فقط مدیر FF360 و `DEBUG` |
| `POST /api/help/debug/session/` | `{"person_external_id":"sam"}` و دریافت `help_token` |
| `POST /api/help/debug/tickets/` | ساخت تیکت آزمایشی برای تاریخچه |

پیش‌فرض Help مال سازمان مشتری است، نه مال توزیع‌کننده. اگر توزیع‌کننده فعال نباشد، popup مستقیم روی FieldFlow360 می‌رود. همکار همان سازمان گفتگوهای شخص دیگر را نمی‌بیند.

## تیکت و چت

| روش و مسیر | چه کسی | کاربرد |
|---|---|---|
| `GET /api/tickets/<id>/` | طرف مجاز | صفحهٔ تیکت، خط زمانی و کارت مشتری |
| `PATCH /api/tickets/<id>/` | نویسندهٔ مجاز | `status` یا `assignee_id` |
| `POST /api/tickets/<id>/messages/` | نویسندهٔ مجاز | `body`. با `"internal": true` یادداشت داخلی است |
| `GET /api/tickets/files/<id>/` | طرف مجاز | دانلود فایل |
| `GET /api/saved-replies/` | کارمند همان طرف | پاسخ‌های آماده |
| `POST /api/saved-replies/` | مدیر همان طرف | `title` و `body` |
| `POST /api/tickets/debug/email/` | مدیر FF360، فقط `DEBUG` | ورود پاسخ ایمیل با `token` و `body` |

اولین پاسخ کارشناس، تیکت را `open` می‌کند و همان کارشناس را مسئول می‌گذارد. یادداشت داخلی در popup مشتری نیست. فایل‌های مجاز تصویر، PDF، ویدئو و zip هستند و هر فایل حداکثر ۲۵ مگابایت است.

وضعیت‌ها: `new`، `open`، `waiting`، `solved`، `closed`. در اجرای واقعی، سه روز بدون پاسخ در وضعیت انتظار تیکت را می‌بندد و به مشتری ایمیل می‌زند. `runserver` هر یک دقیقه تیکت‌های سررسیدشده را چک می‌کند: انتظارِ تمام‌شده را می‌بندد و ایمیل می‌زند، و اگر popup پنج دقیقه بسته مانده باشد جواب کارشناس را ایمیل می‌کند. همین کار را می‌توان با `manage.py close_waiting_tickets` هم اجرا کرد. پاسخ مشتری تا ۷ روز بعد از حل، همان تیکت را باز می‌کند. بعد از آن پیام تازه تیکت جدید می‌سازد.

مدیر FF360 تیکت شرکت را می‌بیند ولی روی تیکت تحت مالکیت توزیع‌کننده فقط‌خواندنی است. کارشناس FF360 تیکت بازشده با خود FieldFlow360 را می‌بیند.

## تلفن یکپارچه و جلسه

تماس داخل پورتال فقط برای FieldFlow360 است. برای آزمایش بدون سرویس تلفن، در `DEBUG` مدیر FF360 با `POST /api/fieldflow360/calls/debug/incoming/` تماس ورودی می‌سازد. اتصال واقعی Google با `GOOGLE_CLIENT_ID` و `GOOGLE_CLIENT_SECRET` کار می‌کند. اتصال واقعی Outlook با `OUTLOOK_CLIENT_ID` و `OUTLOOK_CLIENT_SECRET` کار می‌کند. اگر `account_email` فرستاده شود، در `DEBUG` هنوز تقویم آزمایشی وصل می‌شود.

دعوت جلسه، ورود، Meet now، Schedule، تغییر و لغو ساخته شده‌اند. اتاق جلسه وضعیت افراد، لابی، اشتراک صفحه، ترسیم، چت و ضبط را در بک‌اند نگه می‌دارد. سرویس ویدئو و سرویس ضبط/رونوشت جلسه هنوز انتخاب نشده‌اند؛ در `DEBUG` مدیر FF360 با `POST /api/meetings/<id>/debug/recording/` فایل و رونوشت آزمایشی روی تیکت می‌گذارد.

`GET /api/board/closed/` تیکت‌های بسته را با `page` و `page_size` و همان فیلترهای فهرست برمی‌گرداند. هر ورود، کارمند را Available می‌کند و `POST /api/auth/presence/` آن را دستی عوض می‌کند. لینک جلسه از ۱۰ دقیقه قبل تا ۵ ساعت بعد از شروع (`closes_at`) معتبر است، مگر جلسه زودتر تمام شود.

سرویس تلفن FieldFlow360 سرویس QUO است (نسخهٔ API `2026-03-30`). کلید را در `QUO_API_KEY` فایل `.env` بگذارید و `python manage.py quo_setup_webhook https://<دامنه>` را اجرا کنید. این دستور webhook را فقط برای شمارهٔ FF360 ثبت می‌کند و کلید امضا را در `QUO_WEBHOOK_SECRET` ذخیره می‌کند. سپس سرور را دوباره اجرا و تلفن را وصل کنید.

`POST /api/fieldflow360/phone/quo/` امضای QUO را بررسی می‌کند و تماس ورودی و خروجی، تماس بی‌پاسخ، پیام صوتی، ضبط، رونوشت و خلاصه را روی رکورد تماس می‌نشاند. کارشناس با ایمیل کاربر QUO شناخته می‌شود. فایل‌های صوتی در `media/recordings/quo/` ذخیره و از `GET /api/fieldflow360/calls/<id>/recordings/<recording_id>/` پخش می‌شوند. پاسخ دادن، قطع کردن و تماس گرفتن در برنامهٔ QUO انجام می‌شود، چون API عمومی QUO این کارها را ندارد. در `DEBUG` دستور `python manage.py quo_sample_call` (با `--voicemail` برای پیام صوتی) یک تماس نمونهٔ امضاشده می‌سازد.

مسیر عمومی `POST /api/fieldflow360/phone/events/` هم رویدادهای `incoming`، `answered`، `ended`، `voicemail` و `media` را می‌پذیرد و مقدار `FF360_PHONE_WEBHOOK_SECRET` را در هدر `X-Phone-Secret` می‌خواهد. بیرون از `DEBUG`، اتصال تلفن بدون `QUO_WEBHOOK_SECRET` یا این مقدار رد می‌شود.

## تاریخچهٔ سازمان و نگهداری داده

| روش و مسیر | چه کسی | کاربرد |
|---|---|---|
| `GET /api/customers/<id>/history/` | کارمند مجاز | شمارنده‌ها و تب‌های تیکت، تماس، جلسه و افراد، فقط در محدودهٔ دسترسی همان کارمند |
| `GET /api/customers/<id>/people/<person_id>/delete-data/` | مدیر FF360 | متن تأیید حذف و هشدار تیکت باز |
| `POST /api/customers/<id>/people/<person_id>/delete-data/` | مدیر FF360 | `{"confirm": true}` همهٔ داده‌های آن شخص را برای همیشه حذف می‌کند |
| `GET /api/retention/` | مدیر FF360 | قواعد نگهداری داده |
| `POST /api/retention/debug/run/` | مدیر FF360، فقط `DEBUG` | اجرای فوری پاک‌سازی نگهداری |

ضبط تماس، ضبط جلسه و voicemail بعد از دو سال حذف می‌شوند و رونوشت و خلاصه می‌مانند. تماس `Not a customer` بعد از ۳۰ روز حذف می‌شود. در `DEBUG` حلقهٔ `runserver` این کار را چک می‌کند. در محیط عملیاتی `manage.py run_scheduler` باید جدا اجرا شود و هر `FF360_SCHEDULER_SECONDS` ثانیه، پیش‌فرض ۶۰، موارد سررسیدشده را پاک کند. اجرای دستی با `manage.py apply_retention` یا `manage.py run_scheduler --once` هم ممکن است.

## چه چیزهایی هنوز ساخته نشده

قرارداد واقعی هویت CMS و Tile Design، سرویس تلفن FieldFlow360، سرویس ویدئو و سرویس ضبط/رونوشت جلسه در این نسخه نیستند. مسیرهای `debug` فقط برای تست محلی‌اند.
