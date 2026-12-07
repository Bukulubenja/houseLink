# Yo! Payments public certificates

Used to verify the RSA-SHA1 signatures on Yo! notifications (API spec 6.3.4 and 6.4.3).
Both are public, copied from Yo!'s official repo
[YO-Uganda/YoPaymentsPHP](https://github.com/YO-Uganda/YoPaymentsPHP), as Yo! support directed:

- `Yo_Uganda_Public_Certificate.crt`: production (same key as `YO_PUBLIC_CERT` on Railway)
- `Yo_Uganda_Public_Sandbox_Certificate.crt`: sandbox (a different key)

Local sandbox testing: `YO_PUBLIC_CERT_PATH=apps/payments/certs/Yo_Uganda_Public_Sandbox_Certificate.crt`
