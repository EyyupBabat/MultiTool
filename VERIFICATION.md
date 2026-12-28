# MT 3.0.0 doğrulama kaydı — 25 Kasım 2026

## Otomatik testler
- Python: 119 test (`.venv/bin/python -m unittest discover -s tests`) — geçti (2 platforma bağlı atlama).
- Arayüz: 12 test (`node tests/test_ui_transfer.cjs`) — geçti.
- Uzantı: 56 test (`node --test browser-extension/tests/*.test.js`) — geçti.

## Uçtan uca (gerçek sunucu, geçici veri klasörü, yerel Range sunucusu)
- Yabancı site Origin'i → 403; uzantı Origin'i (`lebhcafakliahpambbkdkdeocmjiehlk`) → CORS 204. Anahtar/token yok.
- Uygulamada model `medium` seçildi → uzantıdan `POST /api/transcribe` işi `medium` ile oluşturdu.
- 40 MB dosya, bağlantı başına ~3,2 MB/sn sınırlı sunucu: 1 bağlantı **12,6 sn**, 8 bağlantı **1,6 sn**. Dosyalar bayt bayt aynı (`cmp`).
- Duraklat → bekle → devam: indirme kaldığı bayttan sürdü, sonuç bayt bayt aynı.
- Uzantının gönderdiği çerez API yanıtlarında görünmedi.
- Mevcut 8 ders kaydı (kopyaları üzerinde) v3 deposunda segmentleriyle açıldı.
- Arayüz gerçek arka uçla headless Brave Origin'de görüntülendi (İndirmeler, Yeni, Ayarlar, indirme penceresi).

## Kurulum
- `setup.sh` çalıştırıldı: v2 sunucusu durduruldu, testler geçti, masaüstü/menü girdisi, simgeler ve native messaging köprüsü kuruldu; v3 sunucusu `127.0.0.1:8765` üzerinde çalışıyor.
- Native host `{"command":"launch"}` → `{"ok": true}`.
- Masaüstündeki eski `MultiTool-2.0.0-ArchLinux.tar.gz(.sha256)` ve `MultiTool-Yeniden-Kur.sh` kaldırıldı. Ders geçmişi ve modeller korundu.

## Doğrulanmayanlar
- Uzantının gerçek tarayıcıda yüklenmesi, medya üstü düğme ve indirme yakalama elle denenmedi (mantığı testlerle denetlendi).
- YouTube vb. canlı sitelerden yt-dlp indirmesi bu oturumda internet olmadan denenmedi.
- Windows betikleri çalıştırılmadı.

## 26 Kasım 2026 — ağ uyumu, YouTube, otomatik uzantı
- Ağ yolu otomatik seçiliyor (`app/network.py`): KDE/GNOME/Windows sistem proxy'si → ortam değişkenleri → doğrudan → yerel VPN istemcisi portları. Bu makinede proxy ortam değişkeni olmadan başlatılan sunucu "Sistem proxy'si (127.0.0.1:7897)" (Clash Verge) yolunu kendisi buldu.
- YouTube: kalite listesi 144p–2160p (önizleme "storyboard" girdileri ayıklandı); 480p MP4 gerçek indirme tamamlandı, başlıkla `~/Downloads` klasörüne kaydedildi (görüntü + ses). MP4'te aynı çözünürlükte H.264/AAC tercih ediliyor.
- MediaFire 4,59 GB: 511 MB'ta kalan indirme kaldığı yerden sürdü; sunucu yeniden başlatılınca da devam etti.
- Başlatıcı: kapanmanın hemen ardından TIME_WAIT nedeniyle "port kullanımda" diyerek açılmama hatası giderildi.
- Testler: Python 175, arayüz 17, uzantı 56 — geçti.

## 3.2.0 — 1 Aralık 2026
- Testler: Python 191, arayüz 26, uzantı 97 — geçti.
- Gerçek YouTube (sistem proxy'si üzerinden): inceleme 4,0 sn, önbellekten 0 sn; 8K (AV1 7680×4320 60fps + AAC,
  1,7 GB) API ile indirildi, ffprobe doğruladı. O an hat ~9 MB/sn ile sınırlıydı (ham paralel ölçüm de 7–9 MB/sn).
- Klasör bekleyen indirme (uzantı/yakalama): klasör seçilene kadar 0 bayt; mini pencerede seçilince
  80 MB 1 sn'de (46,8 MB/sn) tamamlandı.
- Altyazı → .srt/.txt (Rick Astley, Me at the zoo) 0,45 sn. Liste 182 video 2,9 sn; kanal 455 video 4,5 sn,
  TEDx 5000 video 48 sn.
- Arayüz başsız Brave Origin'de ekran görüntüleriyle denetlendi (indirme, transkript, liste, toplu ekle,
  zamanlayıcı, ayarlar, mini klasör ekranı); konsol hatası yok.
- Aynı anda, aynı hatta karşılaştırma (Rick Astley 4K, 233 MB): eski yt-dlp yolu 18,6 sn; yeni hızlı yol
  3,9 sn (60 MB/sn, sayfa önceden okunmuşken — uygulamadaki akış bu).
- Büyük kanal (TEDx): liste penceresi 3,3 sn'de ilk 300 videoyla açılıyor; 10 000 videonun tamamı arka planda 71 sn.
- KDE klasör seçici (`kdialog --getexistingdirectory`) gerçek Wayland masaüstünde açılıp seçimi bekledi.
- Uzantı gerçek tarayıcıda (başsız Brave Origin, `--load-extension`, "her indirmede sor" açık, geçici veri ile):
  GitHub'dan başlatılan indirme yakalandı; MultiTool kaydı `awaiting_folder`, 0 bayt; tarayıcının indirme
  klasörü boş kaldı.
- Denenmedi: Windows (bu makinede yok).
- MT düğmesi (gerçek tarayıcı, uzantı yüklü): önizlemede sol üstte (sağ üstteki ses düğmesi açık), sürükle-bırak
  çalıştı, sayfa yenilenince konum korundu, sürükleme menüyü açmadı.
- 8K yeniden ölçüldü (hat hızlıyken): 1,7 GB AV1 7680×4320 21,6 sn'de, ≈80 MB/sn.
- Uzantıyı Brave'de yenilemeyi kullanıcı kendisi yapacak (brave://extensions → MultiTool ↻).
- Windows: kullanıcı daha sonra setup.ps1 ile deneyecek; sonuçlara göre düzeltilecek.

## 3.3.0 — 2 Aralık 2026
- Testler: Python 206, arayüz 26, uzantı 97 — geçti. Yeni testler 3.2.0 kodunda başarısız oldu (hatayı yakalıyorlar).
- Gerçek YouTube: sıcak oturumda inceleme ≈2,4–4 sn (ilk açılış 5–6 sn); 4 paralel oturumla 12 inceleme 9,4 sn.
- 6 video 360p MP4: düzeltme öncesi 128 sn (ikisi yanlışlıkla 4K indi), sonrası 30,3 sn.
- 4K MP4 (AV1 3840×2160) 31,5 sn. Kanal "Tümü" ve parça parça çizim başsız Brave'de denendi; konsol hatası yok.
- **Denenmedi / doğrulanamadı:** altyazının gerçek YouTube videosuna gömülmesi (deneme sırasında YouTube altyazı sunucusu bu
  bağlantıyı 429 ile sınırladı; yerel sunucuyla test edildi), 8K bu sürümde, Windows.

### 3.3.1
- MT düğmesi gerçek Brave'de gerçek fare tıklamasıyla: 3.2.0 uzantısında menü açılmıyor (hata yeniden üretildi), 3.3.1'de YouTube'da
  açılıyor ve 2160p–144p listeleniyor; sürükleme çalışıyor, sürükleyince menü açılmıyor.
- 8K: zCLOJ9j1k2Y AV1 7680×4320 MP4, 1,8 GB, 304,5 sn (≈6 MB/sn). Mini liste (182 video) ve kanal listeleri (8) canlı okundu.
- Doğrulanamadı: altyazının gerçek YouTube videosuna gömülmesi (429 sürüyor), Windows.

### 3.3.2
- Ayrı Brave profilinde yeniden üretildi: 3.0.0 → 3.3.1 dosyaları + iki yeniden başlatma = eski kod; 3.3.2 = yeni kod.
- `pushState` ile sayfa değişince eski kod ilk adresi, yeni kod o anki adresi gönderiyor.
- Python 208, arayüz 27, uzantı 100 test geçti.

### 3.4.0
- Python 213, arayüz 27, uzantı 101 test geçti. Liste simgesi gerçek Brave'de, sahte YouTube sayfası ve sahte listeli ayrı sunucuyla
  uçtan uca denendi (kanal bölümleri, liste, izleme sayfası, sayfa yenilenmeden geçiş, doğru klasör).
- Denenmedi: gerçek YouTube sayfa yerleşimi, gerçek kanalın toplu indirmesi (YouTube kısıtlaması), ekran kartıyla gerçek transkript
  (NVIDIA kitaplıkları kurulu değil), Windows.

### 3.5.0
- Python 255, arayüz 29, uzantı 102 test geçti (bellek sınırı 3 GB altında). Kapak / bölüm / etiket yazımı gerçek ffmpeg ile mp4, mkv, m4a'da.
- Mini liste penceresi, indirmeler şeridi, bot uyarısı, İnce ayarlar ve uzantı paneli gerçek Brave motorunda (başsız), sahte kayıtlar ve
  sahte YouTube sayfasıyla görüntülendi; yatay taşma yok (1180 / 820 px).
- Denenmedi: gerçek YouTube'dan toplu indirme (bu çıkış IP'sinde bot doğrulaması sürüyor), tarayıcı oturumuyla okuma (kullanıcının
  çerezlerine dokunulmadı), gerçek SponsorBlock verisi, Windows. Boyutlar tahmindir; Shorts süresi listede yok, 40 sn sayılır.

### 3.6.0
- Python 267, arayüz 31, uzantı 103 test geçti. Onay penceresi, bölümler, seçim ve uzantı düğmeleri (önizleme, mini oynatıcı, sürükleme,
  menü altında kalma, kanal düğmesi) Brave motorunda sahte sayfalarla görüntülendi. Kendi penceresi gerçek KWin'de: app_id `multitool`.
- Denenmedi: gerçek YouTube sayfa yerleşimi, gerçek uzun indirme sırasında tempo, Windows (orada tarayıcı penceresi kullanılır).

### 3.6.1
- Python 267, arayüz 31, uzantı 103 test geçti. Düğmeler gerçek youtube.com'da (oturumsuz, Brave motoru) denendi: izleme sayfası, Mix paneli, arama
  sonuçları, küçük kapaklar, sürükleme. Bir Mix gerçekten okundu (169 video). İndirme başlatılmadı; oturum açık ana sayfa denenmedi.

### 3.7.0
- Python 285, arayüz 32, uzantı 103 test geçti. Toplu ekranı Chromium'da (başsız) 16 bağlantılı gerçek ders listesiyle denendi: adlar, tarihler,
  süreler geldi, tekrar eden bağlantı ayıklandı; 1200 ve 620 px'te taşma yok.
- Uzantı dosyaları değişmedi (3.6.1).

## 28 Aralık 2026 — 3.8.0
- Linux: 317 Python, 32 arayüz, 105 uzantı testi geçti. Aynı Python testleri Windows Python 3.12.10 ile Wine altında da geçti
  (platforma bağlı atlamalar dışında).
- 60 transkript, sahte sunucu: 429, bot sorusu, kopan bağlantı ve ortada yeniden başlatma → 60 tamam, 0 hata.
- Gerçek YouTube (hesapsız, 20 video, yalnızca altyazı): 18 tamamlandı; YouTube 429 verdi, 2 video sırada bekledi, 0 hata. Sınır en az
  14 dakika sürdü; program kapatılıp açılınca bekleme korundu.
- Gerçek dosyalar: Wikipedia görseli (JPG), YouTube MP4 480p, YouTube MP3.
- Hız: bağlantı başına sınırlı yerel sunucuda 2,5 → 7,9 MB/sn (8 → 24 bağlantı). Sınırsız gerçek aynada (hattın kendisi dolu)
  belirgin fark yok.
- Bellek (60 sayfalık liste sonrası): 109 → 64 MB.
- Kurulu programda boşta (137 indirme, 21 transkript kaydı; açılıştan hemen sonra): 105 MB. Program ve yt-dlp tek başına ~64 MB.
- Denenmedi: macOS, Windows kurucusu (`setup.cmd`), GitHub Actions, uzantının yeni sürümü gerçek tarayıcıda.

## 28 Aralık 2026 — 3.8.1
- Linux: 325 Python, 32 arayüz, 105 uzantı testi geçti. Wine altında Windows Python 3.12.10: 319 test koştu: 292'si geçti, 27'si platforma bağlı atlandı.
- Gerçek YouTube: 3.8.0'da sırada kalan 2 videonun da metni alındı. Altyazı sunucusu aynı bağlantıyı 1,5 saatten uzun süre sonra da
  reddediyordu; ikisi de sesten yazıya döküldü (deneme için `small` model, dil `en`). 020 listede kendiliğinden bitti ve klasöre
  kaydedildi; 001 silinip Whisper açık olarak elle yeniden eklendi.
- Fazla bağlantıyı 403, 429, 503, 200 (HTML sayfası) ya da kopmayla reddeden yerel sunucu: indirme bayt bayt doğru tamamlanıyor.
  3.8.0 bu testte 403 ve 200 yanıtlarında hataya düşüyordu.
- Denenmedi: macOS, Windows kurucusu, GitHub Actions, uzantı 3.8.0 gerçek tarayıcıda.

## 28 Aralık 2026 — 3.8.2
- GitHub Actions ilk kez çalıştı: 327 Python testi, 32 arayüz ve 105 uzantı testi ile sunucunun açılıp kapanması Linux, Windows ve
  macOS'ta (Apple işlemci) geçti; platforma bağlı testler ilgili sistem dışında atlanır.
- Bulunan hata: sunucu susunca duraklatma 18,6 sn sürüyordu (yerel ölçüm), şimdi 0,08 sn. Gerçek HTTPS indirmesinde 0,05 sn ve
  kaldığı yerden devam ediyor.
- Denenmedi: Windows ve macOS kurucuları ile pencereleri elle, uzantı 3.8.0 gerçek tarayıcıda.
