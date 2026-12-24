# Partition Data Recovery (`v4.0.0` EaseUS-Style Edition) — उपयोगकर्ता पुस्तिका (Hindi User Manual)

यह मार्गदर्शिका आपको आपकी **डिलीट हुई, फ़ॉर्मेट हुई या री-पार्टीशन की गई 256GB एक्सटर्नल SSD** से EaseUS-जैसी आसान प्रक्रिया द्वारा पुरानी फोटो, वीडियो, दस्तावेज़, ईमेल, ऑडियो, डेटाबेस और पुराने फ़ोल्डर वापस पाने में मदद करेगी।

---

## 1. अत्यंत महत्वपूर्ण सुरक्षा नियम (पहले अवश्य पढ़ें)

1. अपनी 256GB SSD को **Format (फ़ॉर्मेट) बिल्कुल न करें**।
2. Windows Disk Management में **Initialize Disk** या नया पार्टीशन न बनाएं।
3. **CHKDSK** या कोई ऑटोमैटिक रिपेयर टूल न चलाएं।
4. मूल SSD में कोई भी नई फ़ाइल या यह सॉफ़्टवेयर इंस्टॉल **न करें**।
5. यह सॉफ़्टवेयर आपकी SSD को हमेशा **STRICT READ-ONLY (केवल पढ़ने योग्य)** मोड में खोलता है।
6. रिकवर की गई फ़ाइलें और `.img` बैकअप इमेज हमेशा **किसी अलग फिजिकल ड्राइव/HDD/SSD** में सेव करें।

> **SSD TRIM और ओवरराइट की सच्चाई:**  
> यदि पुराने पार्टीशन पर नया Windows इंस्टॉल हुआ था या SSD कंट्रोलर ने `TRIM` चला दिया है, तो ओवरराइट हुए सेक्टर या `0x00` (`TRIM-Zeroed`) सेक्टर कोई भी सॉफ़्टवेयर वापस नहीं ला सकता।

---

## 2. इंस्टॉलेशन (Windows 10 / 11 — 64-bit)

1. GitHub Releases (`v4.0.0`) से **`Partition_Data_Recovery_Setup.exe`** (या पोर्टेबल `Partition_Data_Recovery_v4.0.0_Win64.zip`) किसी **दूसरी ड्राइव** पर डाउनलोड करें।
2. फ़ाइल पर **Right-Click → Run as Administrator** चुनकर इंस्टॉल करें और चलाएं।

---

## 3. EaseUS-जैसा 3-चरण रिकवरी तरीका

### चरण 1: Home स्क्रीन से सीधे Drive चुनकर Scan करें
- **Dashboard** खुलते ही **Devices and Drives** में आपकी सभी ड्राइव अलग-अलग कार्ड के रूप में दिखेंगी (जैसे **256GB External SSD**)।
- पहले कार्ड पर **💾 Image** दबाकर किसी दूसरी बड़ी ड्राइव पर `.img` बैकअप बनाना सबसे सुरक्षित रहता है।
- फिर अपनी SSD या बैकअप इमेज के कार्ड पर **🔍 Scan for Lost Data** बटन दबाएं — **Auto Unified Scan** अपने आप शुरू हो जाएगा।
- नीचे **Recycle Bin ($I/$R)**, **Lost Partitions**, और **Full Disk Deep Scan** के सीधे शॉर्टकट कार्ड भी उपलब्ध हैं।

### चरण 2: लाइव फ़ाइलें, Path / Type टैब और Thumbnail Gallery देखें
- स्कैन चलते-चलते ही पहले सेकंड से फाइलें दिखनी शुरू हो जाती हैं (और पीछे **Lost Partitions + $I30 + $Recycle.Bin + Deep RAW Carving** चलता रहता है)।
- आप कभी भी **Pause**, **Resume**, **Stop** या **Save Session** कर सकते हैं।
- बाएँ पैनल में दो टैब हैं:
  - **📁 Path:** `All Found Files`, `Deleted Files`, `Recycle Bin ($I/$R)` (मूल नाम/फ़ोल्डर सहित), `Lost Partitions`, `RAW Carved Files`, `Existing Files` और असली **Folder Tree**।
  - **🏷️ Type:** `Images` (CR2/CR3/NEF/ARW/DNG/PSD/JPG/PNG सहित), `Videos`, `Documents`, `Audio`, `Archives`, `Emails` (`PST`/`EML`), `Databases`, `Executables`, `Other Files` + **Hide Windows OS files** फ़िल्टर।
- बीच वाले पैनल में ऊपर:
  - **☰ List** और **⊞ Thumbnails** बटन से फोटो थंबनेल गैलरी और लिस्ट के बीच स्विच करें।
  - **Location Pills** (`All`, `Deleted`, `Recycle Bin`, `Lost Part.`, `RAW`), **Size** और **Date** से तुरंत फ़िल्टर करें।

### चरण 3: Live Preview, Header Repair और सुरक्षित Recovery
1. दाएँ **Live File Preview** पैनल में फोटो, PDF, DOCX, XLSX, PPTX, TXT, EML, WAV/MP3, ZIP/RAR/7Z और Hex देखें (EXE/स्क्रिप्ट सुरक्षा के लिए कभी रन नहीं होतीं)।
2. यदि किसी JPG, PNG, DOCX/XLSX/PPTX या ZIP का हेडर क्षतिग्रस्त हो, तो **🔧 Check / Repair Header** से जांच करें या नीचे **Repair Headers** टिक रखकर रिकवर करें (यह मूल SSD को नहीं छूता — केवल रिकवर की गई कॉपी को ठीक करता है)।
3. जिन फ़ाइलों को वापस लाना है उन्हें चेक करें और नीचे **Save To...** में किसी **दूसरी हार्ड ड्राइव** का फ़ोल्डर चुनकर नीला **⬇ Recover** बटन दबाएं (या **Recovery Center** से By Type / By Folder / By Partition रिकवर करें)।

---

## 4. समस्या निवारण (Troubleshooting)

- **PhysicalDrive न दिखे:** सॉफ़्टवेयर को **Run as Administrator** से चलाएं।
- **वीडियो फ्रेम प्रीव्यू न दिखे:** सिस्टम में `ffmpeg` इंस्टॉल करें (प्रीव्यू के बिना भी वीडियो पूरा रिकवर होता है)।
- **लॉग फ़ाइल:** `%USERPROFILE%\.ssd_master_recovery\logs\recovery.log` देखें।
