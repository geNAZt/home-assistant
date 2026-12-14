# Cookidoo Mealplanner (`ha-cookidoo-mealplanner`)

Ein HACS-fähiges Home-Assistant-Custom-Component mit integrierter, abhängigkeitsfreier **HelloFresh-Style Lovelace Card** für den **kompletten Cookidoo-Katalog (100.000+ Rezepte, Thermomix TM5/TM6/TM7)** und direkter Integration in **`ha-flaschenpost` (`flaschenpost`)**.

Entwickelt mit Fokus auf **maximale Alltagstauglichkeit**: mehrere Wochen parallel auf Tablet, Smartphone oder Desktop visuell durchblättern, Gerichte mit einem Tipp tauschen oder live den gesamten Cookidoo-Katalog durchsuchen, exakte Flaschenpost-SKUs inkl. eigenem Packungsinhalt verwalten und mit einem Klick **auf den Thermomix („Meine Woche“) & in die Flaschenpost-Einkaufsliste (`"Mealplan"`)** übertragen – ganz ohne YAML oder Entwicklerwerkzeuge.

---

## Features

- **Cookidoo-Vollkatalog-Suche & Background-Crawler (`catalog_search.py`, `crawler.py`, `cookidoo_client.py`)**:
  - Authentifiziert direkt über Cookidoo (`de` / `de-DE`, OAuth2 PKCE + Session Cookies).
  - Durchsucht beim Wochenplanen den **gesamten Cookidoo-Rezeptkatalog** (Algolia-Suchindex + automatischem `/search/{lang}` JSON/HTML-Fallback) gezielt nach **top-bewerteten Hauptgerichten** (Standard `≥ 4,3 ★`, TM7/TM6/TM5-kompatibel).
  - Konfigurierbarer **Entdecker-Regler** (*„Neues aus ganz Cookidoo vs. Unsere Favoriten“*, Standard `80%` Neues entdecken / `20%` gespeicherte Kollektionen & Favoriten) sowie **Favoriten-Trainer**.
  - **Live-Katalogsuche in der Karte** (`🔍 Katalog durchsuchen`) mit Schnellfiltern (*„Unter 25 Min.“*, *„Vegetarisch“*, *„Asiatisch“*, *„Pasta & Reis“*, *„Nur Favoriten“*), Sternebewertungen und Paginierung.
  - Schreibt bestätigte Wochenpläne direkt in den Cookidoo-Kalender (*„Meine Woche“*) auf den Thermomix und puffert geladene Rezeptdetails im LRU-Cache (bis zu `25.000` Rezepte in `.storage`).
- **HelloFresh-Style Wochenplanung & Zutaten-Synergie (`planner.py`)**:
  - Vermeidet Lebensmittelverschwendung durch Frischzutaten-Synergien (z. B. *„♻️ Teilt Kokosmilch & Koriander mit Donnerstag“*).
  - Multi-Wochen-Verwaltung (`week_drafts`) inkl. 6-Wochen-Wiederholungssperre (*Cooldown*) über geplante Wochen hinweg.
  - Berücksichtigt Wochentags- vs. Wochenend-Zeitbudgets (`max_active_minutes_weekday` / `weekend`), Vorlieben, No-Go-Zutaten (auf strukturierten Rezeptzutaten geprüft) und gebannte Rezepte.
  - **5 Vorschläge pro Tag & Instant-Swap**: Tauscht Gerichte blitzschnell aus vorgeladenen Reserve-Kandidaten und füllt Reserven asynchron im Hintergrund nach.
- **Deutsche Mengen- & Einheiten-Normalisierung (`normalizer.py`)**:
  - Automatische Portionen-Skalierung (z. B. Rezept für 4 Portionen → 2 Portionen am Dienstag = Faktor `0.5`).
  - Bereinigung von Zubereitungszusätzen (*„Zwiebeln, halbiert“* → *„Zwiebeln“*, *„1 Dose stückige Tomaten (400 g)“* → `400g Stückige Tomaten`).
  - Flüssigkeits-Umrechnung von Cookidoo-Grammangaben (z. B. *Sahne*, *Milch*, *Kokosmilch*, *Passierte Tomaten*) in `ml` / `L`.
  - Stück-Heuristiken (*1 Zwiebel* ≈ `80g`, *1 Karotte* ≈ `100g`, *1 Paprika* ≈ `180g`, *Bund Kräuter / Limetten* als Ganzzahl-Count).
  - **Haushalts-Ersetzungen** nur für den Einkauf (z. B. *Weizenmehl → Glutenfreies Mehl*).
  - **3-stufige Vorratslogik**: *Kommt auf die Einkaufsliste* vs. *Vorrats-Check („Haben wir meistens da?“)* vs. *Automatisch ausgeblendet (Gewürze & Basis-Vorrat)*.
- **Nahtlose `ha-flaschenpost`-Integration (`stock_sync.py`)**:
  - Harte Integration mit `flaschenpost` über die offiziellen Services:
    - Katalog-Abruf & Kategorie-Abgleich (`flaschenpost.get_catalog`, `flaschenpost.get_categories`).
    - Live-SKU-Auflösung, Preis-, Verfügbarkeits- & Mengenberechnung (`flaschenpost.resolve_items`).
    - **Individueller Packungsinhalt (Custom Pack Units)** direkt im UI je SKU definieren/löschen (`flaschenpost.set_sku_custom_amount`, `flaschenpost.delete_sku_custom_amount`), z. B. wie viele Stück in einer Packung Cannelloni enthalten sind.
    - Interaktiver SKU-Picker zum dauerhaften Verknüpfen oder Ausschließen von Artikeln.
  - Speichert exakt formatierte Artikel über `flaschenpost.save_shopping_list` (`name: "Mealplan"`, `replace: true`) und legt auf Wunsch `Every week` + `Mealplan` zusammen über `flaschenpost.add_shopping_lists_to_cart` in den Warenkorb.
- **Optionales lokales LLM (`llm_client.py`, `translation.py`)**:
  - Unterstützt OpenAI-kompatible Server wie Ollama, `llama.cpp`, LiteLLM oder LM Studio (`response_format: {"type": "json_schema", ...}`) für Rezept-Übersetzung, Zutaten-Normalisierung, Menü-Kuratierung, Favoriten-Analyse und SKU-Tie-Breaking – mit vollständigem deterministischem Fallback, falls kein LLM konfiguriert oder erreichbar ist.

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
   - Live-Lagerprüfung (`flaschenpost.get_catalog` / `flaschenpost.resolve_items`)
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
- `sensor.cookidoo_mealplanner_status`: Zustand (`draft_ready`, `committed`, `generating`, `empty`) mit kompakten Attributen (`week_label`, `week_start`, `planned_count`, `to_buy_count`, `recipe_pool_size`, `target_flaschenpost_list`, `fp_catalog_product_count`, `fp_catalog_syncing`).
- `button.cookidoo_mealplanner_generate_week`: Neuen Wochenvorschlag aus dem Cookidoo-Katalog generieren (behält gepinnte Tage).
- `button.cookidoo_mealplanner_sync_cookidoo`: Gespeicherte Favoriten-Sammlungen neu synchronisieren.

### Services (`services.yaml`)
- `cookidoo_mealplanner.generate_week`: Erstellt einen neuen Wochenplan-Entwurf (`target_week_start`, `ignore_existing_locks`).
- `cookidoo_mealplanner.commit_week`: Überträgt den Plan auf Cookidoo & Flaschenpost (`add_to_cart`, `clear_calendar`).
- `cookidoo_mealplanner.sync_recipes`: Synchronisiert gespeicherte Cookidoo-Favoriten (`force`).
- `cookidoo_mealplanner.discover_catalog_batch`: Lädt schrittweise weitere Rezepte aus dem Cookidoo-Katalog in den lokalen Cache (`batch_size`, `reset`).
- `cookidoo_mealplanner.sync_flaschenpost_catalog`: Synchronisiert das lokale Flaschenpost-Lagersortiment (`force`).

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

Die Unit-Tests (`normalizer.py`, `planner.py`, `catalog_search.py`, `cookidoo_client.py`, `llm_client.py`, `coordinator.py`, `stock_sync.py`, `store.py`) benötigen keine laufende Home-Assistant-Instanz und laufen mit Python 3.12+:

```bash
python3.12 -m unittest discover -s custom_components/cookidoo_mealplanner/tests -t custom_components/cookidoo_mealplanner -v
```
