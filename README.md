# Label Print (Streamlit)

Search a Zoho Inventory PO or PR → edit brand and copies → download a PDF of QR labels
(3.98 × 1 in, two across; QR = SKU) → print.

Only 3 files, no folders: `app.py`, `requirements.txt`, `README.md`.

## Deploy on Streamlit Community Cloud

1. Upload the 3 files to a GitHub repo (Add file → Upload files → Commit changes).
2. Go to https://share.streamlit.io → **Create app** → **Deploy a public app from GitHub**.
   Pick the repo, branch `main`, main file `app.py`.
3. Click **Advanced settings** → **Secrets** and paste (fill in your values):

   ```toml
   ZOHO_CLIENT_ID = "1000.xxxx"
   ZOHO_CLIENT_SECRET = "xxxx"
   ZOHO_ORG_ID = "60075214606"
   ZOHO_DC = "in"
   APP_PASSWORD = "your-team-password"
   ```

4. Click **Deploy**. The app opens on a setup screen (no refresh token yet).
5. In api-console.zoho.in → your Self Client → **Generate Code**, scope
   `ZohoInventory.purchaseorders.READ,ZohoInventory.purchasereceives.READ,ZohoInventory.items.READ`,
   10 minutes, Create, copy the code. Paste it in the app and click **Get refresh token**.
6. In Streamlit: your app → **⋮ → Settings → Secrets**, add a line
   `ZOHO_REFRESH_TOKEN = "the token"` and **Save**. The app restarts and is ready.

## Printing

Open the downloaded PDF and print: label printer, paper **3.98 × 1 in**, scale **100% / Actual size**.

## Run on your own PC

```bash
pip install -r requirements.txt
set ZOHO_CLIENT_ID=...   (and the other values; or create .streamlit/secrets.toml)
streamlit run app.py
```
