# Partition Data Recovery (`v3.0.0`) — उपयोगकर्ता पुस्तिका (Hindi User Manual)

यह मार्गदर्शिका आपको आपकी **डिलीट हुई, फ़ॉर्मेट हुई या री-पार्टीशन की गई 256GB एक्सटर्नल SSD** से सुरक्षित तरीके से पुरानी फोटो, वीडियो, दस्तावेज़, ऑडियो, डेटाबेस, आर्काइव और पुराने फ़ोल्डर वापस पाने में मदद करेगी।

---

## 1. अत्यंत महत्वपूर्ण सुरक्षा नियम (पहले अवश्य पढ़ें)

1. अपनी 256GB SSD को **Format (फ़ॉर्मेट) बिल्कुल न करें**।
2. Windows Disk Management में **Initialize Disk** या नया पार्टीशन न बनाएं।
3. **CHKDSK** या किसी भी ऑटोमैटिक रिपेयर टूल को न चलाएं।
4. मूल SSD में कोई भी नई फ़ाइल या यह सॉफ़्टवेयर इंस्टॉल **न करें**।
5. यह सॉफ़्टवेयर आपकी SSD को हमेशा **STRICT READ-ONLY (केवल पढ़ने योग्य)** मोड में खोलता है।
6. रिकवर की गई फ़ाइलें और डिस्क बैकअप इमेज (`.img`) हमेशा **किसी अलग फिजिकल ड्राइव/HDD/SSD** में सेव करें — एक ही ड्राइव चुनने पर सॉफ़्टवेयर **SAFETY BLOCK** से रोक देता है।

> **SSD TRIM और ओवरराइट की सच्चाई:**  
> यदि पुराने पार्टीशन पर नया Windows इंस्टॉल हुआ है या SSD कंट्रोलर ने `TRIM` चला दिया है, तो ओवरराइट हुए सेक्टर या `0x00` (TRIM-Zeroed) सेक्टर कोई भी सॉफ़्टवेयर वापस नहीं ला सकता। **Partition Data Recovery** केवल वास्तविक उपलब्ध डेटा दिखाता है और TRIM ब्लॉक्स को ईमानदारी से `TRIM-Zeroed` चिह्नित करता है।

---

## 2. इंस्टॉलेशन (Windows 10 / 11 — 64-bit)

### तरीका 1: `Partition_Data_Recovery_Setup.exe` से इंस्टॉल करें (सबसे आसान)
1. GitHub Releases (`v3.0.0`) से `Partition_Data_Recovery_Setup.exe` डाउनलोड करें (इसे अपनी दूसरी ड्राइव पर सेव करें)।
2. फ़ाइल पर **Right-Click → Run as Administrator** चुनें।
3. सेटअप पूरा करें — यह Desktop शॉर्टकट, हिंदी मैनुअल और Uninstaller के साथ इंस्टॉल हो जाएगा।

### तरीका 2: पोर्टेबल `.exe` बंडल से चलाएं
- `Partition_Data_Recovery_v3.0.0_Win64.zip` या `Partition_Data_Recovery.exe` को किसी अलग ड्राइव पर निकालें और **Run as Administrator** करके चलाएं।

### तरीका 3: Python सोर्स कोड से
```powershell
pip install -r requirements.txt
python main.py
```

---

## 3. सॉफ़्टवेयर के मुख्य 12 पेज (Left Sidebar)

1. **Dashboard:** सोर्स डिस्क चुनने, Quick Scan, Lost Partitions, Deep Scan और Recovery Center का सरल होम पैनल।
2. **Connected Drives:** जुड़ी हुई SSD/HDD की पूरी जानकारी (Model, Capacity, Logical/Physical Sector Size, USB Bridge नोट्स, TRIM जांच और Resumable Disk Imaging)।
3. **Partition Manager:** वर्तमान, डिलीट, फ़ॉर्मेट और ओवरलैप होने वाले पार्टीशन का पूरा नक्शा।
4. **Lost Partitions:** पुराने डिलीट/फ़ॉर्मेट हुए पार्टीशन का इतिहास — **Previous Partition Name**, **Previous Drive Letter** (यदि सबूत मिले तो, वरना `Unknown`), **Previous File System**, **Start/End Sector**, **Estimated History**, और मिलने वाली फ़ाइलों की संख्या।
5. **File Types:** श्रेणी के अनुसार फ़िल्टर — **Images, Videos, Documents, Audio, Archives, Databases, Executables, Other Files**।
6. **File Paths:** पुराने फ़ोल्डर और सबफ़ोल्डर की ट्री संरचना (Original Path, Parent Folder, Size, Type, Modified Date, Status)।
7. **Quick Scan** और 8. **Deep Scan:** तीन-पैनल (Left: फ़िल्टर व फ़ोल्डर ट्री | Center: फ़ाइल सूची, सर्च व सॉर्टिंग | Right: Live Preview) तथा **Pause / Resume / Stop / Save Session** बटन।
9. **Scan History:** पुराने सेव किए गए स्कैन को **बिना दोबारा डिस्क स्कैन किए खोलें** या बीच में रुके Deep Scan को **Resume** करें।
10. **Recovery Center:** **Recover Selected**, **Recover All Checked**, **By File Type**, **By Folder**, **By Partition** के विकल्प + HTML/JSON/CSV रिपोर्ट एक्सपोर्ट।
11. **Settings:** Dark/Light थीम, Deep Scan Block Size (1 MB – 16 MB), `Hide Windows OS files` (सिर्फ़ निजी डेटा पर ध्यान देने के लिए) और `Hide duplicate carved files`।
12. **About Software:** इंजन स्थिति (C++17 एक्सेलरेटर / FFmpeg) और सुरक्षा विवरण।

---

## 4. 256GB SSD से डेटा रिकवर करने के आसान चरण

### चरण 1: अपनी SSD पहचानें और डिस्क इमेज बनाएं (Recommended)
1. **Connected Drives** या **Dashboard** पर अपनी **256GB External SSD** (`~238.47 GB`) चुनें।
2. **Backup Image** दबाकर किसी **दूसरी बड़ी हार्ड ड्राइव** पर `.img` बैकअप सेव करें (यदि इमेज बीच में रुक जाए, तो बाद में उसी जगह से Resume भी हो सकती है)।

### चरण 2: पहले Lost Partitions और फिर Deep Scan चलाएं
1. **Lost Partitions** या **Deep Scan** पर जाएं और **Start Deep Scan** दबाएं (पूरी री-पार्टीशन SSD के लिए **Full Disk Scan** चुनें)।
2. इसमें **Pause**, **Resume**, **Stop**, और **Save Session** उपलब्ध हैं — आप बड़ी 256GB ड्राइव का स्कैन सेव करके बाद में आगे बढ़ा सकते हैं।
3. **Settings** में **Hide Windows OS files** चालू रखें ताकि `C:\Windows` सिस्टम फ़ाइलें हट जाएं और आपकी फोटो, वीडियो व दस्तावेज़ पहले दिखें।

### चरण 3: फ़ाइलें जांचें और Live Preview देखें
- Center पैनल में किसी भी फ़ाइल पर क्लिक करके Right पैनल में **Live Preview** देखें:
  - फोटो (JPG, PNG, BMP, GIF, TIFF, WEBP)
  - दस्तावेज़ (PDF, TXT, CSV, RTF, DOCX, XLSX, PPTX)
  - ऑडियो/आर्काइव (WAV, MP3, FLAC, ZIP, TAR, 7Z, RAR)
  - वीडियो थंबनेल (यदि सिस्टम में `ffmpeg` इंस्टॉल हो)
- यदि किसी फ़ाइल में `"Preview Not Available - File Can Still Be Recovered"` दिखे (जैसे `.exe` या विशेष फॉर्मेट), तो घबराएं नहीं — फ़ाइल सुरक्षित रूप से रिकवर हो सकती है (सॉफ़्टवेयर सुरक्षा के लिए किसी `.exe`/स्क्रिप्ट को रन नहीं करता)।

### चरण 4: दूसरी ड्राइव में सुरक्षित रिकवरी करें
1. **Recovery Center** पर जाएं (या Center पैनल में फ़ाइलें Check करके **Recover Checked** दबाएं)।
2. **Browse Destination** से **किसी दूसरी हार्ड ड्राइव** का फ़ोल्डर चुनें।
3. अपनी ज़रूरत के अनुसार **Recover Selected**, **Recover By File Type**, **Recover By Folder**, या **Recover By Partition** चलाएं।
4. सॉफ़्टवेयर पहले से मौजूद फ़ाइलों को **Overwrite** नहीं करता और हर रिकवर की गई फ़ाइल का SHA-256 सत्यापन लॉग रखता है।

---

## 5. रिकवरी संभावना (Probability) और स्थिति का अर्थ

| स्थिति (Status) | संभावना | अर्थ |
|---|---|---|
| **Good** (हरा) | 75% – 99% | मेटाडेटा या फ़ाइल सिग्नेचर सुरक्षित हैं; फ़ाइल ठीक से खुलने की प्रबल संभावना। |
| **Partial** (पीला) | 35% – 74% | फ़ाइल आंशिक रूप से टुकड़ों में है या कुछ सेक्टर अधूरे/बैड हैं। |
| **Poor** (लाल) | 1% – 34% | डेटा काफी क्षतिग्रस्त या आंशिक रूप से ओवरराइट है। |
| **TRIM-Zeroed** (लाल) | 0% – 5% | सैंपल किए गए ब्लॉक `0x00` हैं — SSD TRIM द्वारा मिटाया जा चुका है। |

---

## 6. सामान्य समस्याएँ और समाधान (Troubleshooting)

- **PhysicalDrive नहीं दिख रहे / Access Denied:**  
  सॉफ़्टवेयर पर Right-Click करके **Run as Administrator** चुनें।
- **वीडियो प्रीव्यू नहीं दिख रहा:**  
  सिस्टम पर `ffmpeg` इंस्टॉल करके PATH में जोड़ें। प्रीव्यू के बिना भी वीडियो पूरी तरह रिकवर हो सकता है।
- **लॉग फ़ाइल कहाँ मिलती है?**  
  विस्तृत रिकवरी लॉग `%USERPROFILE%\.ssd_master_recovery\logs\recovery.log` में सुरक्षित रहते हैं।
- **यदि TRIM 90%+ दिखे या SSD बार-बार डिस्कनेक्ट हो:**  
  तुरंत स्कैन रोककर SSD हटा दें और किसी **Professional Data Recovery Lab (PC-3000 हार्डवेयर)** की मदद लें।
