# Cookidoo Mealplanner (`ha-cookidoo-mealplanner`)

Ein HACS-fähiges Home-Assistant-Custom-Component mit integrierter, abhängigkeitsfreier **HelloFresh-Style Lovelace Card** für den **kompletten Cookidoo-Katalog (100.000+ Rezepte, Thermomix TM6/TM7)** und direktem Export in die **`flaschenpost`**-Integration.

Entwickelt mit Fokus auf **maximale Alltagstauglichkeit**: Woche auf Tablet, Smartphone oder Desktop visuell durchblättern, Gerichte mit einem Tipp tauschen oder live den gesamten Cookidoo-Katalog durchsuchen, Vorräte abhaken und mit einem einzigen Klick **auf den Thermomix („Meine Woche“) & in die Flaschenpost-Einkaufsliste (`"Mealplan"`)** übertragen – ganz ohne YAML oder Entwicklerwerkzeuge.

---

## Features

- **Cookidoo-Vollkatalog-Suche (`catalog_search.py` + `cookidoo-api`)**:
  - Authentifiziert direkt über Cookidoo (`de` / `de-DE`, OAuth2 PKCE + Session Cookies).
  - Durchsucht beim Wochenplanen den **gesamten Cookidoo-Rezeptkatalog** (Algolia-Suchindex + automatischem `/search/{lang}` JSON/HTML-Fallback) gezielt nach **top-bewerteten Hauptgerichten** (Standard `≥ 4,3 ★`, TM7/TM6-kompatibel).
  - Konfigurierbarer **Entdecker-Regler** (*„Neues aus ganz Cookidoo vs. Unsere Favoriten“*, Standard `80%` Neues entdecken / `20%` gespeicherte Kollektionen & Favoriten).
  - **Live-Katalogsuche in der Karte** (`🔍 Katalog durchsuchen`) mit Schnellfiltern (*„Unter 25 Min.“*, *„Vegetarisch“*, *„Asiatisch“*, *„Pasta & Reis“*, *„Nur Favoriten“*), Sternebewertungen und Paginierung.
  - Schreibt bestätigte Wochenpläne direkt in den Cookidoo-Kalender (*„Meine Woche“*) auf den Thermomix und puffert geladene Rezeptdetails im LRU-Cache (`1.000` Rezepte in `.storage`).
- **HelloFresh-Style Wochenplanung & Zutaten-Synergie (`planner.py`)**:
  - Vermeidet Lebensmittelverschwendung durch Frischzutaten-Synergien (z. B. *„♻️ Teilt Kokosmilch & Koriander mit Donnerstag“*).
  - Berücksichtigt Wochentags- vs. Wochenend-Zeitbudgets (`max_active_minutes_weekday` / `weekend`), Vorlieben, No-Go-Zutaten (auf strukturierten Rezeptzutaten geprüft!), gebannte Rezepte und 6-Wochen-Wiederholungssperre (*Cooldown*).
  - **Instant-Swap**: Tauscht Gerichte blitzschnell aus vorgeladenen Reserve-Kandidaten und füllt Reserven asynchron im Hintergrund nach.
- **Deutsche Mengen- & Einheiten-Normalisierung (`normalizer.py`)**:
  - Automatische Portionen-Skalierung (z. B. Rezept für 4 Portionen → 2 Portionen am Dienstag = Faktor `0.5`).
  - Bereinigung von Zubereitungszusätzen (*„Zwiebeln, halbiert“* → *„Zwiebeln“*, *„1 Dose stückige Tomaten (400 g)“* → `400g Stückige Tomaten`).
  - Flüssigkeits-Umrechnung von Cookidoo-Grammangaben (z. B. *Sahne*, *Milch*, *Kokosmilch*, *Passierte Tomaten*) in `ml` / `L`.
  - Stück-Heuristiken (*1 Zwiebel* ≈ `80g`, *1 Karotte* ≈ `100g`, *1 Paprika* ≈ `180g`, *Bund Kräuter / Limetten* als Ganzzahl-Count).
  - **Haushalts-Ersetzungen** nur für den Einkauf (z. B. vorbefüllt für Glutenfrei: *Weizenmehl → Glutenfreies Mehl*, *Spaghetti → Glutenfreie Spaghetti*, *Sojasauce → Glutenfreie Sojasauce*).
  - **3-stufige Vorratslogik**: *Kommt auf die Einkaufsliste* vs. *Vorrats-Check („Haben wir meistens da?“)* vs. *Automatisch ausgeblendet (Gewürze & Basis-Vorrat)*.
- **Nahtlose `flaschenpost`-Integration**:
  - Speichert exakt formatierte Artikel (`400ml Kochen & Vorrat::Kokosmilch`, `600g Fleisch & Fisch::Hähnchenbrustfilet`, `2 Obst & Gemüse::Limetten`) über `flaschenpost.save_shopping_list` (`name: "Mealplan"`, `replace: true`).
  - Optional: Direktes Zusammenführen von `"Every week"` + `"Mealplan"` in den Warenkorb (`flaschenpost.add_shopping_lists_to_cart`).
  - Optional: Live-Verfügbarkeits- & Preisprüfung im lokalen Flaschenpost-Lager via `flaschenpost.search_products`.
- **Optionales lokales LLM (OpenAI-kompatibel)**:
  - Unterstützt lokale Server wie Ollama, `llama.cpp` oder LiteLLM (`response_format: {"type": "json_object"}`) für dynamische Suchbegriff-Expansion, intelligente Menü-Kuratierung und automatisches Zutatencaching – mit vollständigem deterministischem Fallback, falls kein LLM konfiguriert oder erreichbar ist.

---

## Installation

### Option 1: Über HACS (Custom Repository)
1. In Home Assistant **HACS → Integrationen → ⋮ → Benutzerdefinierte Repositories** öffnen.
2. Repository-URL hinzufügen und als Kategorie **Integration** wählen.
3. **Cookidoo Mealplanner** installieren und Home Assistant neu starten.

### Option 2: Manuelle Installation
1. Den Ordner `custom_components/cookidoo_mealplanner` in das Home-Assistant-Verzeichnis `<config>/custom_components/cookidoo_mealplanner` kopieren.
2. Home Assistant neu starten.

---

## Einrichtung (UI Config Flow)

1. Unter **Einstellungen → Geräte & Dienste → + Integration hinzufügen** nach **Cookidoo Mealplanner** suchen.
2. **Schritt 1 (Cookidoo)**: E-Mail, Passwort, Land (`de`) und Sprache (`de-DE`) eingeben. Sowohl die Cookidoo-Anmeldung als auch der Vollkatalog-Suchzugriff werden live geprüft.
3. **Schritt 2 (Flaschenpost)**:
   - Ziel-Einkaufsliste (Standard: `Mealplan`)
   - Wiederkehrende Liste zum Zusammenführen (Standard: `Every week`)
   - Live-Lagerprüfung (`flaschenpost.search_products`)
   - Standard-Optionen für Warenkorb-Merge & Cookidoo-Kalenderbereinigung
4. **Schritt 3 (Optionales lokales LLM)**: Base-URL (z. B. `http://192.168.1.50:11434/v1`), optional API-Key und Modellname (z. B. `qwen2.5:14b`) eintragen – oder leer lassen für den rein deterministischen Modus.

Alle Optionen lassen sich später jederzeit über **Konfigurieren** (OptionsFlow) anpassen.

---

## Lovelace Card einbinden

Die Integration registriert das Frontend-Modul `/cookidoo_mealplanner/cookidoo-mealplanner-card.js` **vollautomatisch** beim Start (sowohl im Lovelace-Storage-Modus als auch im YAML-Modus über `extra_js_url`). Es ist keine manuelle Ressourcen-Konfiguration nötig.

Einfach eine neue Ansicht (z. B. mit **Panel-Ansicht / 1 Karte**) anlegen und folgende Karte hinzufügen:

```yaml
type: custom:cookidoo-mealplanner-card
title: Unser Wochenplan
```

---

## Entitäten, Services & WebSocket API

### Entitäten
- `sensor.cookidoo_mealplanner_status`: Zustand (`draft_ready`, `committed`, `generating`, `empty`) mit kompakten Attributen (`week_label`, `week_start`, `planned_count`, `to_buy_count`, `recipe_pool_size`, `target_flaschenpost_list`).
- `button.cookidoo_mealplanner_generate_week`: Neuen Wochenvorschlag aus dem Cookidoo-Katalog generieren (behält gepinnte Tage).
- `button.cookidoo_mealplanner_sync_cookidoo`: Gespeicherte Favoriten-Sammlungen neu synchronisieren.

### Services (`services.yaml`)
- `cookidoo_mealplanner.generate_week`: Erstellt einen neuen Wochenplan-Entwurf (`target_week_start`, `ignore_existing_locks`).
- `cookidoo_mealplanner.commit_week`: Überträgt den Plan auf Cookidoo & Flaschenpost (`add_to_cart`, `clear_calendar`).
- `cookidoo_mealplanner.sync_recipes`: Synchronisiert gespeicherte Cookidoo-Favoriten (`force`).

---

## Beispiel-Automation: Jeden Mittwoch um 17:00 Uhr neuen Wochenplan + Push-Benachrichtigung

Diese Automation erstellt am Mittwochnachmittag automatisch einen neuen Vollkatalog-Wochenentwurf für die kommende Woche und sendet eine interaktive Benachrichtigung an die Home Assistant Companion App, die direkt in die Dashboard-Ansicht (z. B. `/lovelace/wochenplan`) springt:

```yaml
alias: "Wochenplan: Mittwoch 17:00 Entwurf & Benachrichtigung"
description: >-
  Erstellt jeden Mittwoch um 17:00 Uhr automatisch einen neuen Wochenplan-Entwurf
  aus dem Cookidoo-Katalog und sendet eine Mobile-App-Benachrichtigung.
mode: single
triggers:
  - trigger: time
    at: "17:00:00"
conditions:
  - condition: time
    weekday:
      - wed
actions:
  - action: cookidoo_mealplanner.generate_week
    data:
      ignore_existing_locks: false
    response_variable: week_draft
  - action: notify.mobile_app_handy_frau
    data:
      title: "🍽️ Neuer Wochenplan ist bereit!"
      message: >-
        {{ week_draft.planned_count | default(5) }} Gerichte für
        {{ week_draft.week_label | default('nächste Woche') }} vorgeschlagen
        ({{ week_draft.to_buy_count | default(0) }} frische Zutaten).
        Tippe hier zum Durchsehen & Bestellen.
      data:
        url: /lovelace/wochenplan
        clickAction: /lovelace/wochenplan
        tag: cookidoo_mealplanner_weekly
        actions:
          - action: URI
            title: "👀 Woche ansehen"
            uri: /lovelace/wochenplan
```

*(Tipp: Passe `notify.mobile_app_handy_frau` und den Dashboard-Pfad `/lovelace/wochenplan` an deine eigene Companion-App-Entität und Ansicht an.)*

---

## Tests ausführen

Die Unit-Tests für `normalizer.py`, `planner.py` und `catalog_search.py` benötigen keine laufende Home-Assistant-Instanz und laufen mit Python 3.11+:

```bash
python3 -m unittest discover -s custom_components/cookidoo_mealplanner/tests -t custom_components/cookidoo_mealplanner -v
```
