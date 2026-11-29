# PackPilot v74.4 — macOS

## Co zawiera ta adaptacja
- Logikę zamówień, wag, gabarytów, reguł pakowania i lokalnej bazy z przekazanego projektu v74.4.
- Przygotowanie Google Chrome na macOS przez uruchomienie kopii profilu użytkownika z portem Chrome DevTools.
- Wykrywanie karty Apilo przez Chrome DevTools Protocol na `127.0.0.1:9222`.
- Aktywowanie Chrome i karty Apilo z poziomu PackPilot.
- Ikonę `.icns` generowaną z `branding/PackPilot.png`.
- Budowanie natywnego instalatora DMG dla architektury komputera, na którym uruchomiono build.
- GitHub Actions budujące oddzielnie Intel (`x86_64`) i Apple Silicon (`arm64`).

## Budowanie lokalne na Macu
1. Zainstaluj Google Chrome.
2. Upewnij się, że Python 3.12 jest dostępny i zawiera moduł Tkinter.
3. Otwórz Terminal w katalogu głównym projektu (tym, w którym są foldery `source`, `packaging`, `branding`, `macOS`).
4. Uruchom:
   `chmod +x macOS/build_macos.command`
   `macOS/build_macos.command`
5. Wynik zależy od architektury Maca:
   - Intel: `dist/PackPilot_v74.4_macOS_x86_64.dmg`
   - Apple Silicon: `dist/PackPilot_v74.4_macOS_arm64.dmg`

## Budowanie przez GitHub
Po przesłaniu całego projektu do repozytorium:
1. Otwórz zakładkę Actions.
2. Wybierz „Build PackPilot macOS DMG”.
3. Kliknij „Run workflow”.
4. Workflow buduje dwie natywne wersje na odpowiednich runnerach.
5. Pobierz artefakty `PackPilot-v74.4-macOS-Intel` i `PackPilot-v74.4-macOS-Apple-Silicon`.

## Ważne przed wydaniem
- Kod i konfiguracja zostały przygotowane do pierwszego builda; nie zostały jeszcze uruchomione na fizycznym Macu ani zweryfikowane przez zakończony build GitHub Actions.
- DMG nie jest podpisany certyfikatem Apple Developer ID ani notaryzowany. macOS może wyświetlić ostrzeżenie Gatekeeper przy uruchomieniu aplikacji pobranej z internetu.
- Po instalacji trzeba jednorazowo załadować rozszerzenie Chrome jako „Load unpacked” z folderu `~/ApiloAutomat/chrome_extension` w `chrome://extensions` i włączyć je. Sama aplikacja nie może po cichu instalować rozszerzeń Chrome.
- Pierwsze przygotowanie Chrome kopiuje profil do `~/ApiloAutomat/ChromeProfilSterowany`; oryginalny profil Chrome pozostaje nietknięty. Chrome zostanie zamknięty i ponownie uruchomiony z kopią profilu.
- Baza produktów jest lokalna na danym komputerze; nie synchronizuje się automatycznie między Windows i Mac.
- iOS/iPhone wymaga osobnej aplikacji mobilnej i nie jest częścią tego pakietu macOS.

## Bezpieczeństwo
PackPilot nie tworzy etykiet ani nie nadaje przesyłek. Przed przekazaniem aplikacji do pracy należy wykonać test importu zamówień, reguł wag/gabarytów i uzupełniania pól na rzeczywistym koncie Apilo.
