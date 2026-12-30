# Spool Drawings Checking — Laptop Sync + HTML5 PWA + Android APK

## Overview
- **`laptop_sync/`**: Python Desktop GUI & CLI that lets you configure **multiple local folder locations** containing Spool Drawing PDFs and sync them to **Supabase** (Storage + Database).
- **`web/`**: Responsive **HTML5 + Offline PWA** site. Works identically on your laptop browser, mobile browser (over mobile data or Wi-Fi), and inside the Android APK. Includes **Save All Offline** (IndexedDB) so you can open and check drawings **without your laptop** and even **without internet**.
- **`android_apk/`**: Complete Android Gradle project wrapping `web/` with `WebViewAssetLoader` and a native `AndroidBridge` to open cached PDFs directly in your phone's PDF viewer.

---

## 1. One-Time Cloud Setup (Supabase)
1. Create a free project at [supabase.com](https://supabase.com).
2. Open **SQL Editor** in Supabase and run `supabase_setup.sql`.
3. Copy your **Project URL** and **Anon Key** from **Project Settings -> API**.

---

## 2. Sync Multiple Folders from Laptop
1. Double-click `laptop_sync/Run_Sync_App.bat` (or run `python laptop_sync/sync_app.py`).
2. Paste your **Supabase URL** and **Supabase Key**, then click **Save Settings & Update Web Config**.
3. Click **+ Add Folder...** to add as many laptop folder locations as you want (e.g., `Area 1 - Piping`, `Area 2 - Isometrics`).
4. Click **Sync All Folders Now**.
   - Only new or modified PDFs (checked via SHA-256 hash) are uploaded.
   - Existing `Checked` / `Issue` statuses and remarks from mobile are preserved.
5. Click **Open HTML Site (Laptop Preview)** to view the exact same web interface on your laptop.

---

## 3. Use on Mobile Phone (Mobile Data + Offline Without Laptop)

### Option A: Android APK
- Build `android_apk` using **Android Studio** (open `android_apk/` -> **Build -> Build APK(s)**), **OR**
- Push this folder to **GitHub** and run the **Build Android APK** GitHub Action (`.github/workflows/build-apk.yml`) to download `app-debug.apk`.
- Install `app-debug.apk` on your Android phone.
- Open **Spool Drawings** -> tap **Settings** (if not pre-filled via `web/config.js`) -> tap **Sync Cloud** -> tap **Save All Offline**.
- Once saved offline, all drawings open **without the laptop** and **without internet**.

### Option B: Instant Mobile PWA (No APK Build Needed)
- Host the `web/` folder on any static host (e.g. Cloudflare Pages, Netlify, GitHub Pages, or Vercel).
- Open the URL on your phone's Chrome/Safari -> tap **Add to Home Screen**.
- Tap **Sync Cloud** and **Save All Offline**.
