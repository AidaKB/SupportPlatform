# FF360 Support

بک‌اند روز اول برای قابلیت‌های SUP-BACKLOG-01 و SUP-BACKLOG-02، صفحات ۳ تا ۸ سند.

## اجرای محلی

پروژه با Python 3.12، Django، Django REST Framework و PostgreSQL اجرا می‌شود. برای دیتابیس محلی، Docker Desktop را باز کنید و در PowerShell از پوشهٔ پروژه اجرا کنید.

```powershell
& "$env:LOCALAPPDATA\Programs\Python\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (-not (Test-Path .env)) {
    .\.venv\Scripts\python.exe -c "from pathlib import Path; import secrets; example = Path('.env.example').read_text(); Path('.env').write_text(example.replace('POSTGRES_PASSWORD=', 'POSTGRES_PASSWORD=' + secrets.token_urlsafe(32)))"
}
docker compose up -d --wait postgres
.\.venv\Scripts\python.exe manage.py migrate
.\.venv\Scripts\python.exe manage.py test
.\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000
```

Docker Compose یک PostgreSQL 17 محلی روی `127.0.0.1:5433` راه می‌اندازد و داده‌ها را در volume نگه می‌دارد. نام پیش‌فرض دیتابیس `ff360_support` است. برای اتصال به PostgreSQL موجود، مقادیر `POSTGRES_DB`، `POSTGRES_USER`، `POSTGRES_PASSWORD`، `POSTGRES_HOST` و `POSTGRES_PORT` را در `.env` یا متغیرهای محیطی تنظیم کنید. کاربر دیتابیس برای اجرای تست‌های Django باید مجوز ساخت دیتابیس تست را داشته باشد.

در اجرای محلی، ارسال دعوت‌نامه و بازیابی رمز در ترمینال Django چاپ می‌شود. نشانی پیش‌فرض لینک‌ها `http://127.0.0.1:8000` است و با `FF360_PORTAL_ORIGIN` تنظیم می‌شود. تنظیمات خصوصی `.env`، کلید محلی Django و محیط مجازی در Git نادیده گرفته می‌شوند.

## دادهٔ آزمایشی برای اولین ورود

در ترمینال دیگری `manage.py shell` را با Python محیط مجازی باز کنید. کد زیر فقط برای ساخت دادهٔ آزمایشی روی دیتابیس محلی است. تمام حساب‌های ساخته‌شده از طریق API از مسیر دعوت عبور می‌کنند.

```python
from getpass import getpass
from accounts.models import Distributor, Role, User

User.objects.create_user(
    email="admin@example.com",
    password=getpass("Local test password: "),
    full_name="Test Admin",
    role=Role.FF360_ADMIN,
)
distributor, _ = Distributor.objects.get_or_create(name="Prairie Drainage")
print(distributor.pk)
```

روش ایجاد نخستین FF360 Admin در محیط واقعی به تصمیم تیم محصول و عملیات وابسته است. سرویس `issue_invitation(..., is_owner=True)` برای اتصال دعوت مالک به جریان ساخت توزیع‌کننده در روز ۲ آماده است. قبل از تنظیم حساب، جریان غیرفعال‌سازی عضو می‌تواند `Invitation.revoke()` را فراخوانی کند.

## API روز اول

همهٔ مسیرها زیر `/api/auth/` هستند. برای تست با Postman، ابتدا `GET csrf/` بزنید و کوکی `csrftoken` را در همان نشست نگه دارید. مقدار `csrf_token` پاسخ را در هدر `X-CSRFToken` درخواست‌های POST بفرستید. پس از ورود یا ساخت حساب، از توکن تازهٔ پاسخ استفاده کنید. برای شبیه‌سازی دستگاه دوم، یک نشست با کوکی‌های مستقل به کار ببرید.

| روش و مسیر | ورودی و کاربرد |
|---|---|
| `GET csrf/` | دریافت توکن CSRF |
| `POST login/` | `email`، `password` و `next` اختیاری برای مسیر داخلی |
| `GET me/` | مشاهدهٔ حساب و وضعیت نشست فعلی |
| `POST logout/` | خروج و ثبت وضعیت Offline |
| `POST invitations/` | `email`، `role` و `full_name` اختیاری. برای دعوت به توزیع‌کننده از طرف FF360 Admin، شناسهٔ `distributor_id` را هم بفرستید. |
| `POST invitations/<id>/resend/` | ارسال مجدد و دریافت شناسهٔ دعوت جدید |
| `GET setup/<token>/` | اعتبارسنجی دعوت و دریافت ایمیل ثابت و نام اولیه |
| `POST setup/<token>/` | `full_name`، `password` و `repeat_password` |
| `POST password/forgot/` | `email` |
| `GET password/reset/<id>/<token>/` | اعتبارسنجی لینک بازیابی و دریافت توکن CSRF |
| `POST password/reset/<id>/<token>/` | `password` و `repeat_password` |
| `POST password/change/` | `current_password`، `password` و `repeat_password` |

مقادیر نقش برای دعوت عبارت‌اند از `ff360_admin`، `ff360_agent`، `distributor_admin` و `distributor_agent`. مدیر توزیع‌کننده فقط به تیم خودش دعوت می‌فرستد یا دعوت همان تیم را دوباره ارسال می‌کند. مسیرهای `redirect_to` قرارداد محلی بک‌اند برای فرانت‌اند هستند. صفحهٔ بورد، صفحهٔ ورود و صفحهٔ تیکت در دامنهٔ این API پیاده‌سازی نشده‌اند.

## تست دستی

1. با مدیر آزمایشی وارد شوید و هم یک کارشناس FF360 و هم یک کارشناس توزیع‌کننده دعوت کنید. لینک‌های ترمینال باید اطلاعات دعوت را نشان دهند و ساخت حساب با هر لینک باید به بورد همان طرف اشاره کند.
2. برای همان دعوت ابتدا دو رمز متفاوت و سپس یک رمز ۷ کاراکتری بفرستید. پس از رد شدن هر دو، رمز معتبر بفرستید. یک بار دیگر لینک مصرف‌شده را باز کنید و پیام ورود را بررسی کنید.
3. دعوت دیگری بسازید و دوباره ارسال کنید. لینک قبلی باید رد شود و لینک جدید کار کند. برای ایمیلی که در تیم دیگری حساب یا دعوت دارد، دوباره دعوت بفرستید و رد شدن درخواست را بررسی کنید.
4. پنج بار رمز اشتباه بفرستید. درخواست پنجم و ورود با رمز درست در مدت قفل باید رد شوند. ورود با ایمیل دیگر باید ممکن باشد.
5. با یک نشست دوم وارد شوید. از نشست اول بازیابی رمز بخواهید، لینک ترمینال را مصرف کنید و اعتبار نشست دوم را با `me/` بررسی کنید. استفادهٔ دوباره از لینک باید رد شود. پاسخ درخواست بازیابی برای ایمیل ثبت‌شده و ناشناس باید یکسان باشد.
6. پس از ورود با `next: "/tickets/1042/"`، مقدار `redirect_to` را بررسی کنید. سپس خروج بزنید و با ورود بعدی وضعیت Offline را ببینید. آزمون‌های خودکار انقضای ۷روزهٔ دعوت، ۱ساعتهٔ بازیابی و ۱۲ساعتهٔ بی‌فعالیتی را پوشش می‌دهند.
