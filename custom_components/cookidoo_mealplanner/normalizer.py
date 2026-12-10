"""German culinary unit normalization, substitution, and Flaschenpost formatting."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
import math
import re
from typing import Any
from uuid import uuid4

# Unicode fraction replacements
_UNICODE_FRACTIONS: dict[str, float] = {
    "½": 0.5,
    "¼": 0.25,
    "¾": 0.75,
    "⅓": 1.0 / 3.0,
    "⅔": 2.0 / 3.0,
    "⅛": 0.125,
    "⅜": 0.375,
    "⅝": 0.625,
    "⅞": 0.875,
}

# Known liquids that Cookidoo measures by weight (g) instead of volume (ml)
LIQUID_GRAM_EQUIVALENTS: set[str] = {
    "milch",
    "vollmilch",
    "fettarme milch",
    "hafermilch",
    "haferdrink",
    "mandelmilch",
    "mandeldrink",
    "sojamilch",
    "sahne",
    "schlagsahne",
    "kochsahne",
    "hafersahne",
    "kokosmilch",
    "kokoscreme",
    "buttermilch",
    "kefir",
    "passierte tomaten",
    "passata",
    "tomatenpassata",
    "sojasauce",
    "glutenfreie sojasauce",
    "tamari",
    "worcestersauce",
    "fischsauce",
    "teriyakisauce",
    "gemüsebrühe",
    "hühnerbrühe",
    "rinderbrühe",
    "brühe",
    "fond",
    "gemüsefond",
    "weißwein",
    "rotwein",
    "apfelsaft",
    "orangensaft",
    "zitronensaft",
    "limettensaft",
    "essig",
    "balsamico",
    "weißweinessig",
    "apfelessig",
    "reisessig",
    "ahornsirup",
    "agavendicksaft",
    "olivenöl",
    "rapsöl",
    "sonnenblumenöl",
    "sesamöl",
    "pflanzenöl",
    "bratöl",
    "kokosöl",
    "leinöl",
    "walnussöl",
    "wasser",
}

# Produce sold by weight on Flaschenpost when recipes specify piece count
PIECE_TO_GRAMS: dict[str, tuple[float, str]] = {
    "zwiebel": (80.0, "Zwiebeln"),
    "zwiebeln": (80.0, "Zwiebeln"),
    "rote zwiebel": (80.0, "Rote Zwiebeln"),
    "rote zwiebeln": (80.0, "Rote Zwiebeln"),
    "gemüsezwiebel": (200.0, "Zwiebeln"),
    "schalotte": (35.0, "Schalotten"),
    "schalotten": (35.0, "Schalotten"),
    "karotte": (100.0, "Karotten"),
    "karotten": (100.0, "Karotten"),
    "möhre": (100.0, "Karotten"),
    "möhren": (100.0, "Karotten"),
    "paprika": (180.0, "Paprika"),
    "paprikaschote": (180.0, "Paprika"),
    "paprikaschoten": (180.0, "Paprika"),
    "rote paprika": (180.0, "Paprika"),
    "gelbe paprika": (180.0, "Paprika"),
    "grüne paprika": (180.0, "Paprika"),
    "zucchini": (250.0, "Zucchini"),
    "kartoffel": (120.0, "Kartoffeln"),
    "kartoffeln": (120.0, "Kartoffeln"),
    "süßkartoffel": (250.0, "Süßkartoffeln"),
    "süßkartoffeln": (250.0, "Süßkartoffeln"),
    "tomate": (110.0, "Tomaten"),
    "tomaten": (110.0, "Tomaten"),
    "rispentomate": (110.0, "Rispentomaten"),
    "rispentomaten": (110.0, "Rispentomaten"),
    "apfel": (150.0, "Äpfel"),
    "äpfel": (150.0, "Äpfel"),
    "banane": (120.0, "Bananen"),
    "bananen": (120.0, "Bananen"),
    "champignon": (25.0, "Champignons"),
    "champignons": (25.0, "Champignons"),
}

# Items sold per piece or bunch (aggregated as integer count)
COUNT_ITEMS: dict[str, str] = {
    "petersilie": "Petersilie",
    "schnittlauch": "Schnittlauch",
    "koriander": "Koriander",
    "basilikum": "Basilikum",
    "dill": "Dill",
    "minze": "Minze",
    "rosmarin": "Rosmarin",
    "limette": "Limetten",
    "limetten": "Limetten",
    "zitrone": "Zitronen",
    "zitronen": "Zitronen",
    "orange": "Orangen",
    "orangen": "Orangen",
    "avocado": "Avocados",
    "avocados": "Avocados",
    "gurke": "Salatgurke",
    "gurken": "Salatgurke",
    "salatgurke": "Salatgurke",
    "salatgurken": "Salatgurke",
    "frühlingszwiebel": "Frühlingszwiebeln",
    "frühlingszwiebeln": "Frühlingszwiebeln",
    "lauchzwiebel": "Frühlingszwiebeln",
    "lauchzwiebeln": "Frühlingszwiebeln",
    "ei": "Eier",
    "eier": "Eier",
    "brokkoli": "Brokkoli",
    "blumenkohl": "Blumenkohl",
    "eisbergsalat": "Eisbergsalat",
    "romanasalat": "Romanasalat",
    "aubergine": "Aubergine",
    "auberginen": "Aubergine",
    "lauch": "Lauch",
    "porree": "Lauch",
    "fenchel": "Fenchel",
    "knoblauch": "Knoblauch",
    "knoblauchzehe": "Knoblauch",
    "knoblauchzehen": "Knoblauch",
    "chili": "Chili",
    "chilischote": "Chili",
    "chilischoten": "Chili",
    "baguette": "Baguette",
    "tortilla": "Tortilla Wraps",
    "tortillas": "Tortilla Wraps",
    "wrap": "Tortilla Wraps",
    "wraps": "Tortilla Wraps",
}

# Default pack size when a recipe says "1 Dose X" or "1 Becher Y" without "(400 g)"
CONTAINER_DEFAULTS: dict[str, tuple[float, str]] = {
    "kokosmilch": (400.0, "ml"),
    "stückige tomaten": (400.0, "g"),
    "gehackte tomaten": (400.0, "g"),
    "passierte tomaten": (500.0, "ml"),
    "kichererbsen": (240.0, "g"),
    "kidneybohnen": (250.0, "g"),
    "mais": (285.0, "g"),
    "sahne": (200.0, "ml"),
    "schlagsahne": (200.0, "ml"),
    "crème fraîche": (150.0, "g"),
    "schmand": (200.0, "g"),
    "saure sahne": (200.0, "g"),
    "joghurt": (150.0, "g"),
    "naturjoghurt": (500.0, "g"),
    "mozzarella": (125.0, "g"),
    "feta": (150.0, "g"),
    "hirtenkäse": (150.0, "g"),
    "frischkäse": (175.0, "g"),
    "ricotta": (250.0, "g"),
    "mascarpone": (250.0, "g"),
    "gnocchi": (500.0, "g"),
    "blätterteig": (275.0, "g"),
    "pizzateig": (400.0, "g"),
}

# Canonical aliases so variants aggregate together cleanly
CANONICAL_ALIASES: dict[str, str] = {
    "sahne": "Schlagsahne",
    "süße sahne": "Schlagsahne",
    "schlagsahne": "Schlagsahne",
    "creme fraiche": "Crème fraîche",
    "crème fraiche": "Crème fraîche",
    "creme fraîche": "Crème fraîche",
    "crème fraîche": "Crème fraîche",
    "zwiebel": "Zwiebeln",
    "zwiebeln": "Zwiebeln",
    "rote zwiebel": "Rote Zwiebeln",
    "rote zwiebeln": "Rote Zwiebeln",
    "knoblauchzehe": "Knoblauch",
    "knoblauchzehen": "Knoblauch",
    "knoblauch": "Knoblauch",
    "karotte": "Karotten",
    "karotten": "Karotten",
    "möhre": "Karotten",
    "möhren": "Karotten",
    "kartoffel": "Kartoffeln",
    "kartoffeln": "Kartoffeln",
    "vorwiegend festkochende kartoffeln": "Kartoffeln",
    "festkochende kartoffeln": "Kartoffeln",
    "mehligkochende kartoffeln": "Kartoffeln",
    "tomate": "Tomaten",
    "tomaten": "Tomaten",
    "cherrytomate": "Cherrytomaten",
    "cherrytomaten": "Cherrytomaten",
    "kirschtomate": "Cherrytomaten",
    "kirschtomaten": "Cherrytomaten",
    "stückige tomaten": "Stückige Tomaten",
    "gehackte tomaten": "Gehackte Tomaten",
    "passierte tomaten": "Passierte Tomaten",
    "paprika": "Paprika",
    "paprikaschote": "Paprika",
    "paprikaschoten": "Paprika",
    "frühlingszwiebel": "Frühlingszwiebeln",
    "frühlingszwiebeln": "Frühlingszwiebeln",
    "lauchzwiebel": "Frühlingszwiebeln",
    "lauchzwiebeln": "Frühlingszwiebeln",
    "ei": "Eier",
    "eier": "Eier",
    "limette": "Limetten",
    "limetten": "Limetten",
    "zitrone": "Zitronen",
    "zitronen": "Zitronen",
    "gurke": "Salatgurke",
    "salatgurke": "Salatgurke",
    "avocado": "Avocados",
    "avocados": "Avocados",
    "champignon": "Champignons",
    "champignons": "Champignons",
    "hähnchenbrust": "Hähnchenbrustfilet",
    "hähnchenbrustfilet": "Hähnchenbrustfilet",
    "hähnchenfilet": "Hähnchenbrustfilet",
    "putenbrust": "Putenbrust",
    "putenschnitzel": "Putenschnitzel",
    "rinderhack": "Rinderhackfleisch",
    "rinderhackfleisch": "Rinderhackfleisch",
    "hackfleisch": "Hackfleisch",
    "gemischtes hackfleisch": "Hackfleisch gemischt",
    "basmatireis": "Basmatireis",
    "jasminreis": "Jasminreis",
    "reis": "Reis",
    "parmesan": "Parmesan",
    "parmigiano": "Parmesan",
    "emmentaler": "Emmentaler",
    "gouda": "Gouda",
    "mozzarella": "Mozzarella",
    "feta": "Feta",
    "hirtenkäse": "Hirtenkäse",
    "tomatenmark": "Tomatenmark",
    "petersilie": "Petersilie",
    "koriander": "Koriander",
    "schnittlauch": "Schnittlauch",
    "basilikum": "Basilikum",
    "ingwer": "Ingwer",
    "babyspinat": "Babyspinat",
    "spinat": "Spinat",
    "weißkohl": "Weißkohl",
    "rotkohl": "Rotkohl",
    "spitzkohl": "Spitzkohl",
    "lachsfilet": "Lachsfilet",
    "lachs": "Lachsfilet",
    "garnelen": "Garnelen",
    "tofu": "Tofu",
    "kichererbsen": "Kichererbsen",
    "kidneybohnen": "Kidneybohnen",
    "rote linsen": "Rote Linsen",
    "linsen": "Linsen",
    "kokosmilch": "Kokosmilch",
    "currypaste": "Currypaste",
    "rote currypaste": "Rote Currypaste",
    "grüne currypaste": "Grüne Currypaste",
}

# Built-in German ingredient -> Flaschenpost Category::Product dictionary
BUILTIN_FLASCHENPOST_MAP: dict[str, tuple[str, str]] = {
    # Obst & Gemüse
    "zwiebeln": ("Obst & Gemüse", "Zwiebeln"),
    "rote zwiebeln": ("Obst & Gemüse", "Rote Zwiebeln"),
    "schalotten": ("Obst & Gemüse", "Schalotten"),
    "knoblauch": ("Obst & Gemüse", "Knoblauch"),
    "karotten": ("Obst & Gemüse", "Karotten"),
    "kartoffeln": ("Obst & Gemüse", "Kartoffeln"),
    "süßkartoffeln": ("Obst & Gemüse", "Süßkartoffeln"),
    "paprika": ("Obst & Gemüse", "Paprika"),
    "zucchini": ("Obst & Gemüse", "Zucchini"),
    "tomaten": ("Obst & Gemüse", "Tomaten"),
    "rispentomaten": ("Obst & Gemüse", "Rispentomaten"),
    "cherrytomaten": ("Obst & Gemüse", "Cherrytomaten"),
    "salatgurke": ("Obst & Gemüse", "Salatgurke"),
    "frühlingszwiebeln": ("Obst & Gemüse", "Frühlingszwiebeln"),
    "champignons": ("Obst & Gemüse", "Champignons"),
    "brokkoli": ("Obst & Gemüse", "Brokkoli"),
    "blumenkohl": ("Obst & Gemüse", "Blumenkohl"),
    "aubergine": ("Obst & Gemüse", "Aubergine"),
    "lauch": ("Obst & Gemüse", "Lauch"),
    "fenchel": ("Obst & Gemüse", "Fenchel"),
    "babyspinat": ("Obst & Gemüse", "Babyspinat"),
    "spinat": ("Obst & Gemüse", "Spinat"),
    "weißkohl": ("Obst & Gemüse", "Weißkohl"),
    "spitzkohl": ("Obst & Gemüse", "Spitzkohl"),
    "rotkohl": ("Obst & Gemüse", "Rotkohl"),
    "ingwer": ("Obst & Gemüse", "Ingwer"),
    "chili": ("Obst & Gemüse", "Chili"),
    "avocados": ("Obst & Gemüse", "Avocado"),
    "limetten": ("Obst & Gemüse", "Limetten"),
    "zitronen": ("Obst & Gemüse", "Zitronen"),
    "äpfel": ("Obst & Gemüse", "Äpfel"),
    "bananen": ("Obst & Gemüse", "Bananen"),
    "petersilie": ("Obst & Gemüse", "Petersilie"),
    "koriander": ("Obst & Gemüse", "Koriander"),
    "schnittlauch": ("Obst & Gemüse", "Schnittlauch"),
    "basilikum": ("Obst & Gemüse", "Basilikum"),
    "dill": ("Obst & Gemüse", "Dill"),
    "minze": ("Obst & Gemüse", "Minze"),
    "rosmarin": ("Obst & Gemüse", "Rosmarin"),
    "eisbergsalat": ("Obst & Gemüse", "Eisbergsalat"),
    "rucola": ("Obst & Gemüse", "Rucola"),
    # Eier & Molkerei
    "eier": ("Eier & Molkerei", "Eier"),
    "milch": ("Eier & Molkerei", "Milch"),
    "vollmilch": ("Eier & Molkerei", "Vollmilch"),
    "hafermilch": ("Eier & Molkerei", "Haferdrink"),
    "butter": ("Eier & Molkerei", "Butter"),
    "schlagsahne": ("Eier & Molkerei", "Schlagsahne"),
    "kochsahne": ("Eier & Molkerei", "Kochsahne"),
    "crème fraîche": ("Eier & Molkerei", "Crème fraîche"),
    "schmand": ("Eier & Molkerei", "Schmand"),
    "saure sahne": ("Eier & Molkerei", "Saure Sahne"),
    "naturjoghurt": ("Eier & Molkerei", "Naturjoghurt"),
    "joghurt": ("Eier & Molkerei", "Joghurt"),
    "griechischer joghurt": ("Eier & Molkerei", "Griechischer Joghurt"),
    "quark": ("Eier & Molkerei", "Speisequark"),
    "magerquark": ("Eier & Molkerei", "Magerquark"),
    "buttermilch": ("Eier & Molkerei", "Buttermilch"),
    "mascarpone": ("Eier & Molkerei", "Mascarpone"),
    # Käse
    "mozzarella": ("Käse", "Mozzarella"),
    "feta": ("Käse", "Feta"),
    "hirtenkäse": ("Käse", "Hirtenkäse"),
    "parmesan": ("Käse", "Parmesan"),
    "frischkäse": ("Käse", "Frischkäse"),
    "gouda": ("Käse", "Gouda"),
    "emmentaler": ("Käse", "Emmentaler"),
    "cheddar": ("Käse", "Cheddar"),
    "ricotta": ("Käse", "Ricotta"),
    "halloumi": ("Käse", "Halloumi"),
    # Fleisch & Fisch
    "hähnchenbrustfilet": ("Fleisch & Fisch", "Hähnchenbrustfilet"),
    "putenbrust": ("Fleisch & Fisch", "Putenbrust"),
    "putenschnitzel": ("Fleisch & Fisch", "Putenschnitzel"),
    "rinderhackfleisch": ("Fleisch & Fisch", "Rinderhackfleisch"),
    "hackfleisch": ("Fleisch & Fisch", "Hackfleisch"),
    "hackfleisch gemischt": ("Fleisch & Fisch", "Hackfleisch gemischt"),
    "lachsfilet": ("Fleisch & Fisch", "Lachsfilet"),
    "garnelen": ("Fleisch & Fisch", "Garnelen"),
    "speck": ("Fleisch & Fisch", "Speckwürfel"),
    "schinkenwürfel": ("Fleisch & Fisch", "Schinkenwürfel"),
    "tofu": ("Fleisch & Fisch", "Tofu"),
    # Kochen & Vorrat
    "kokosmilch": ("Kochen & Vorrat", "Kokosmilch"),
    "stückige tomaten": ("Kochen & Vorrat", "Stückige Tomaten"),
    "gehackte tomaten": ("Kochen & Vorrat", "Gehackte Tomaten"),
    "passierte tomaten": ("Kochen & Vorrat", "Passierte Tomaten"),
    "tomatenmark": ("Kochen & Vorrat", "Tomatenmark"),
    "basmatireis": ("Reis & Getreide", "Basmatireis"),
    "jasminreis": ("Reis & Getreide", "Jasminreis"),
    "reis": ("Reis & Getreide", "Reis"),
    "risottoreis": ("Reis & Getreide", "Risottoreis"),
    "milchreis": ("Reis & Getreide", "Milchreis"),
    "couscous": ("Reis & Getreide", "Couscous"),
    "quinoa": ("Reis & Getreide", "Quinoa"),
    "rote linsen": ("Reis & Getreide", "Rote Linsen"),
    "linsen": ("Reis & Getreide", "Linsen"),
    "haferflocken": ("Kochen & Vorrat", "Haferflocken"),
    "kichererbsen": ("Obst- & Gemüsekonserven", "Kichererbsen"),
    "kidneybohnen": ("Obst- & Gemüsekonserven", "Kidneybohnen"),
    "mais": ("Obst- & Gemüsekonserven", "Mais"),
    "glutenfreie spaghetti": ("Nudeln & Kartoffelprodukte", "Glutenfreie Spaghetti"),
    "glutenfreie nudeln": ("Nudeln & Kartoffelprodukte", "Glutenfreie Nudeln"),
    "glutenfreies mehl": ("Backen & Dessert", "Glutenfreies Mehl"),
    "glutenfreies paniermehl": ("Kochen & Vorrat", "Glutenfreies Paniermehl"),
    "glutenfreie sojasauce": ("Saucen", "Glutenfreie Sojasauce"),
    "sojasauce": ("Saucen", "Sojasauce"),
    "spaghetti": ("Nudeln & Kartoffelprodukte", "Spaghetti"),
    "penne": ("Nudeln & Kartoffelprodukte", "Penne"),
    "nudeln": ("Nudeln & Kartoffelprodukte", "Nudeln"),
    "gnocchi": ("Frisch & Fertig", "Gnocchi"),
    "rote currypaste": ("Saucen", "Rote Currypaste"),
    "grüne currypaste": ("Saucen", "Grüne Currypaste"),
    "currypaste": ("Saucen", "Currypaste"),
    "pesto": ("Saucen", "Pesto"),
    "senf": ("Saucen", "Senf"),
    "honig": ("Kochen & Vorrat", "Honig"),
    "erdnussbutter": ("Kochen & Vorrat", "Erdnussbutter"),
    "mandeln": ("Snacks & Süßes", "Mandeln"),
    "cashewkerne": ("Snacks & Süßes", "Cashewkerne"),
    "pinienkerne": ("Snacks & Süßes", "Pinienkerne"),
    "walnüsse": ("Snacks & Süßes", "Walnüsse"),
    "sojasprossen": ("Obst & Gemüse", "Mungobohnensprossen"),
    "mungobohnensprossen": ("Obst & Gemüse", "Mungobohnensprossen"),
    "sojabohnenkeimlinge": ("Obst & Gemüse", "Mungobohnensprossen"),
    "edamame": ("Tiefkühl", "Edamame"),
    "zitronengras": ("Obst & Gemüse", "Zitronengras"),
    "kaffir-limettenblätter": ("Obst & Gemüse", "Kaffir-Limettenblätter"),
    "sesamöl": ("Kochen & Vorrat", "Sesamöl"),
    "olivenöl": ("Kochen & Vorrat", "Olivenöl"),
    "rapsöl": ("Kochen & Vorrat", "Rapsöl"),
    "sonnenblumenöl": ("Kochen & Vorrat", "Sonnenblumenöl"),
    "reisessig": ("Kochen & Vorrat", "Reisessig"),
    "balsamico": ("Kochen & Vorrat", "Balsamico"),
    "zimt": ("Kochen & Vorrat", "Zimt"),
    "szechuanpfeffer": ("Kochen & Vorrat", "Szechuanpfeffer"),
    "fischsauce": ("Saucen", "Fischsauce"),
    "teriyakisauce": ("Saucen", "Teriyakisauce"),
    "limettensaft": ("Limo & Saft", "Limettensaft"),
    "zitronensaft": ("Limo & Saft", "Zitronensaft"),
    # Backwaren
    "baguette": ("Backwaren", "Baguette"),
    "tortilla wraps": ("Backwaren", "Tortilla Wraps"),
    "toast": ("Backwaren", "Toast"),
    # Tiefkühl
    "tk erbsen": ("Tiefkühl", "Erbsen"),
    "erbsen": ("Tiefkühl", "Erbsen"),
}

_UNIT_MAP: dict[str, str] = {
    "g": "g",
    "gr": "g",
    "gramm": "g",
    "kg": "kg",
    "kilo": "kg",
    "kilogramm": "kg",
    "ml": "ml",
    "milliliter": "ml",
    "l": "l",
    "ltr": "l",
    "liter": "l",
    "el": "el",
    "esslöffel": "el",
    "tl": "tl",
    "teelöffel": "tl",
    "prise": "prise",
    "prisen": "prise",
    "msp": "msp",
    "messerspitze": "msp",
    "spritzer": "spritzer",
    "schuss": "schuss",
    "tropfen": "tropfen",
    "stück": "stk",
    "stck": "stk",
    "stk": "stk",
    "st": "stk",
    "zehe": "zehe",
    "zehen": "zehe",
    "bund": "bund",
    "bünde": "bund",
    "zweig": "zweig",
    "zweige": "zweig",
    "stiel": "stiel",
    "stiele": "stiel",
    "blatt": "blatt",
    "blätter": "blatt",
    "dose": "dose",
    "dosen": "dose",
    "packung": "packung",
    "packungen": "packung",
    "pck": "packung",
    "pkg": "packung",
    "päckchen": "packung",
    "becher": "becher",
    "glas": "glas",
    "gläser": "glas",
    "flasche": "flasche",
    "flaschen": "flasche",
    "tüte": "tüte",
    "tüten": "tüte",
    "kopf": "kopf",
    "köpfe": "kopf",
    "stange": "stange",
    "stangen": "stange",
    "scheibe": "scheibe",
    "scheiben": "scheibe",
    "handvoll": "handvoll",
    "x": "stk",
}

_UNIT_VALUES_SET: frozenset[str] = frozenset(_UNIT_MAP.values())
_TRACE_UNITS = frozenset({"tl", "el", "prise", "msp", "spritzer", "schuss", "tropfen"})
_CONTAINER_UNITS = frozenset({"dose", "packung", "becher", "glas", "flasche", "tüte"})

_NOISE_ADJECTIVES = frozenset({
    "frisch",
    "frische",
    "frischer",
    "frisches",
    "klein",
    "kleine",
    "kleiner",
    "kleines",
    "groß",
    "große",
    "großer",
    "großes",
    "mittelgroß",
    "mittelgroße",
    "mittelgroßer",
    "kalt",
    "kalte",
    "kaltes",
    "warm",
    "warme",
    "warmes",
    "heiß",
    "heiße",
    "heißes",
    "lauwarm",
    "lauwarme",
    "lauwarmes",
    "weich",
    "weiche",
    "weiches",
    "gekühlt",
    "gekühlte",
    "gekühltes",
    "zimmerwarm",
    "zimmerwarme",
    "etwas",
    "wenig",
    "reichlich",
    "nach geschmack",
    "zum garnieren",
    "zum braten",
    "zum bestreuen",
    "optional",
    "ca.",
    "ca",
    "etwa",
    "bio",
})

_PAREN_WEIGHT_RE = re.compile(
    r"\((?:[^()]*?\b)?(?:ca\.?\s*)?(?:je\s*)?"
    r"(?P<amt>\d+(?:[.,]\d+)?)\s*(?P<unit>kg|g|gr|gramm|ml|l|liter)\b[^()]*\)",
    re.IGNORECASE,
)
_DESC_QTY_UNIT_RE = re.compile(
    r"^\s*(?:ca\.?\s*)?(?P<qty>(?:\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?"
    r"(?:\s+\d+/\d+)?|\d+/\d+|[½¼¾⅓⅔⅛⅜⅝⅞]))\s*(?P<unit>[a-zA-ZäöüÄÖÜß.]+)?\s*(?P<rest>.*)$"
)
_LEADING_QTY_RE = re.compile(
    r"^\s*(?:ca\.?\s*)?(?P<qty>(?:\d+(?:[.,]\d+)?(?:\s*[-–]\s*\d+(?:[.,]\d+)?)?"
    r"(?:\s+\d+/\d+)?|\d+/\d+|[½¼¾⅓⅔⅛⅜⅝⅞]))\s*(?P<unit>[a-zA-ZäöüÄÖÜß.]+)?\s+(?P<name>.+)$"
)
_PAREN_STRIP_RE = re.compile(r"\([^)]*\)")
_MULTI_SPACE_RE = re.compile(r"\s{2,}")
_ODER_STRIP_RE = re.compile(r"\s+oder\s+.*$", re.IGNORECASE)
_RANGE_NUM_RE = re.compile(r"^(\d+(?:\.\d+)?)\s*[-–]\s*(\d+(?:\.\d+)?)$")
_MIXED_NUM_RE = re.compile(r"^(\d+)\s+(\d+)/(\d+)$")
_FRAC_NUM_RE = re.compile(r"^(\d+)/(\d+)$")
_VP_COMPACT_RE = re.compile(r"[\s_-]+")
_UNICODE_FRAC_PATTERNS: tuple[tuple[str, float, re.Pattern[str]], ...] = tuple(
    (char, val, re.compile(rf"(\d+)\s*{re.escape(char)}"))
    for char, val in _UNICODE_FRACTIONS.items()
)


@dataclass
class NormalizedIngredient:
    """Single normalized ingredient occurrence from one recipe."""

    raw_name: str
    canonical_name: str
    amount: float
    unit: str  # "g", "ml", "stk", "trace"
    pantry_bucket: str  # "to_buy", "pantry_check", "always_ignore"
    category: str | None
    product: str
    substitution: tuple[str, str] | None = None
    is_trace: bool = False
    el_equivalent: float = 0.0
    article_id: int | None = None
    not_available: bool = False


def _replace_unicode_fractions(text: str) -> str:
    """Replace unicode fraction chars in text with decimal representations."""
    if text.isascii():
        return text
    out = text
    for char, val, pat in _UNICODE_FRAC_PATTERNS:
        if char in out:
            out = pat.sub(lambda m, v=val: str(float(m.group(1)) + v), out)
            out = out.replace(char, str(val))
    return out


@lru_cache(maxsize=4096)
def _parse_number(raw: str | None) -> float | None:
    """Parse number, fraction, range, or German decimal into float."""
    if not raw:
        return None
    cleaned = _replace_unicode_fractions(raw.strip()).replace(",", ".")
    # Range e.g. "1 - 2" or "150-200"
    range_match = _RANGE_NUM_RE.match(cleaned)
    if range_match:
        low = float(range_match.group(1))
        high = float(range_match.group(2))
        return round((low + high) / 2.0, 2)
    # Mixed fraction e.g. "1 1/2"
    mixed_match = _MIXED_NUM_RE.match(cleaned)
    if mixed_match:
        denom = float(mixed_match.group(3))
        if denom > 0:
            return float(mixed_match.group(1)) + float(mixed_match.group(2)) / denom
    # Simple fraction "1/2"
    frac_match = _FRAC_NUM_RE.match(cleaned)
    if frac_match:
        denom = float(frac_match.group(2))
        if denom > 0:
            return float(frac_match.group(1)) / denom
    try:
        return float(cleaned)
    except ValueError:
        return None


@lru_cache(maxsize=1024)
def _normalize_unit(raw_unit: str | None) -> str:
    """Normalize German culinary unit tokens."""
    if not raw_unit:
        return ""
    u = raw_unit.strip().lower().rstrip(".")
    return _UNIT_MAP.get(u, u)


@lru_cache(maxsize=8192)
def clean_ingredient_name(name: str) -> str:
    """Strip preparation notes, parenthetical hints, and noise adjectives."""
    text = (name or "").strip()
    if not text:
        return ""

    # Remove everything after first comma (e.g. "Zwiebeln, halbiert")
    if "," in text:
        text = text.split(",", 1)[0].strip()

    # Remove parenthetical info (e.g. "(Dose)", "(ca. 400 g)", "(in Stücken)")
    if "(" in text:
        text = _PAREN_STRIP_RE.sub(" ", text)
    if "  " in text:
        text = _MULTI_SPACE_RE.sub(" ", text)
    text = text.strip()

    # Strip trailing qualifiers after " - " or " oder "
    if "oder" in text.lower():
        text = _ODER_STRIP_RE.sub("", text).strip()

    # Strip leading noise adjectives word by word
    words = text.split()
    while len(words) > 1 and words[0].lower().rstrip(".,") in _NOISE_ADJECTIVES:
        words.pop(0)
    while len(words) > 1 and words[-1].lower().rstrip(".,") in _NOISE_ADJECTIVES:
        words.pop()

    cleaned = " ".join(words).strip(" -–,.")
    return cleaned


@lru_cache(maxsize=8192)
def canonicalize_ingredient_name(cleaned_name: str) -> str:
    """Map cleaned German ingredient string to canonical aggregation form."""
    if not cleaned_name:
        return ""
    lower = cleaned_name.lower().strip()
    if lower in CANONICAL_ALIASES:
        return CANONICAL_ALIASES[lower]
    # Check suffix/pattern normalizations for common compound variants
    if "weizenmehl" in lower:
        return "Weizenmehl"
    if "gemüsebrühe" in lower and "paste" in lower:
        return "Gewürzpaste für Gemüsebrühe"
    if "salz" in lower and "pfeffer" in lower:
        return "Salz und Pfeffer"
    # Title-preserve original capitalization for clean display
    return cleaned_name[0].upper() + cleaned_name[1:] if len(cleaned_name) > 1 else cleaned_name.upper()


_NATURALLY_GF_EXCLUSIONS: dict[str, tuple[str, ...]] = {
    "mehl": (
        "mandelmehl",
        "kokosmehl",
        "reismehl",
        "buchweizenmehl",
        "maismehl",
        "kichererbsenmehl",
        "kartoffelmehl",
        "kastanienmehl",
        "sojamehl",
        "hafermehl",
    ),
    "nudeln": ("glasnudeln", "reisnudeln", "sobanudeln", "zucchininudeln"),
}

_SAFE_PANTRY_COMPOUNDS: dict[str, set[str]] = {
    "reis": {"basmatireis", "jasminreis", "langkornreis", "naturreis", "parboiled reis", "vollkornreis"},
    "milch": {"vollmilch", "frischmilch", "h-milch", "fettarme milch", "kuhmilch"},
    "essig": {"weißweinessig", "rotweinessig", "apfelessig", "branntweinessig"},
}

_VALID_SUB_UNITS = frozenset({"g", "ml", "stk"})


def _normalize_sub_unit(raw: Any) -> str:
    """Normalize substitution rule unit ('', 'g', 'ml', 'stk')."""
    u = str(raw or "").strip().lower()
    if u in ("kg", "g", "gr", "gramm"):
        return "g"
    if u in ("l", "ltr", "liter", "ml", "milliliter"):
        return "ml"
    if u in ("stk", "stck", "stück", "stueck", "st", "count", "unit"):
        return "stk"
    return u if u in _VALID_SUB_UNITS else ""


def _parse_substitution_entry(
    key: str, val: Any
) -> tuple[str, str, str, str, float | None] | None:
    """Parse string or dict substitution rule into (key_clean, target_clean, from_unit, to_unit, amount)."""
    key_clean = str(key or "").strip()
    if not key_clean:
        return None
    if isinstance(val, dict):
        target_clean = str(val.get("target") or val.get("replacement") or key_clean).strip() or key_clean
        from_unit = _normalize_sub_unit(val.get("from_unit"))
        to_unit = _normalize_sub_unit(val.get("unit"))
        raw_amt = val.get("amount")
        amt: float | None = None
        if raw_amt is not None and str(raw_amt).strip() != "":
            try:
                parsed_amt = float(str(raw_amt).replace(",", "."))
                if parsed_amt > 0:
                    amt = parsed_amt
            except (TypeError, ValueError):
                amt = None
        if target_clean.lower() == key_clean.lower() and not to_unit and amt is None:
            return None
        return key_clean, target_clean, from_unit, to_unit, amt
    target_clean = str(val or "").strip()
    if not target_clean:
        return None
    return key_clean, target_clean, "", "", None


def _freeze_substitutions(
    substitutions: dict[str, Any] | None,
) -> tuple[tuple[str, str, str, str, float | None], ...]:
    """Convert arbitrary substitution dict (with str or dict values) into a hashable tuple."""
    if not substitutions:
        return ()
    frozen: list[tuple[str, str, str, str, float | None]] = []
    for key, val in substitutions.items():
        parsed = _parse_substitution_entry(str(key), val)
        if parsed is not None:
            frozen.append(parsed)
    return tuple(frozen)


@lru_cache(maxsize=256)
def _compile_substitution_rules(
    sub_items: tuple[tuple[str, str, str, str, float | None], ...],
) -> tuple[
    tuple[str, str, str, str, str, str, float | None, tuple[str, ...], re.Pattern[str]],
    ...,
]:
    rules = []
    ordered = sorted(
        sub_items,
        key=lambda item: (1 if item[2] else 0, len(item[0])),
        reverse=True,
    )
    for key_clean, rep_clean, from_unit, to_unit, amt in ordered:
        key_lower = key_clean.lower()
        rep_lower = rep_clean.lower()
        excls = _NATURALLY_GF_EXCLUSIONS.get(key_lower, ())
        pat = re.compile(rf"(?<![a-zäöüß]){re.escape(key_lower)}(?![a-zäöüß])")
        rules.append(
            (key_clean, rep_clean, key_lower, rep_lower, from_unit, to_unit, amt, excls, pat)
        )
    return tuple(rules)


def _format_sub_badge(
    key_clean: str,
    rep_clean: str,
    source_unit: str,
    to_unit: str,
    amt: float | None,
) -> tuple[str, str]:
    """Build compact readable (left, right) badge pair for substitution pill."""
    if not to_unit and amt is None:
        return key_clean, rep_clean
    eff_unit = to_unit or source_unit or "stk"
    left = f"{key_clean} ({source_unit})" if source_unit else key_clean
    if amt is not None:
        amt_disp = format_amount_display(amt, eff_unit)
        if eff_unit == "stk":
            amt_disp = f"{amt_disp} Stk."
        right = f"{amt_disp} {rep_clean}" if amt_disp else rep_clean
    else:
        right = f"({eff_unit}) {rep_clean}"
    return left, right


def _match_substitution_rule(
    candidate_names: tuple[str, ...],
    source_unit: str,
    substitutions: dict[str, Any] | None,
    *,
    allow_unit_override: bool = True,
) -> tuple[str, str, float | None, tuple[str, str]] | None:
    """Match the first applicable substitution rule for (names, source_unit).

    Returns (target_name, to_unit, to_amount, (badge_left, badge_right)) or None.
    """
    if not substitutions:
        return None
    frozen = _freeze_substitutions(substitutions)
    if not frozen:
        return None
    rules = _compile_substitution_rules(frozen)

    seen_lower: set[str] = set()
    clean_candidates: list[tuple[str, str]] = []
    for cname in candidate_names:
        s = (cname or "").strip()
        if not s:
            continue
        sl = s.lower()
        if sl not in seen_lower:
            seen_lower.add(sl)
            clean_candidates.append((s, sl))
    if not clean_candidates:
        return None

    for key_clean, rep_clean, key_lower, rep_lower, from_unit, to_unit, amt, excls, pat in rules:
        if from_unit and source_unit != from_unit:
            continue
        if not allow_unit_override and (to_unit or amt is not None) and from_unit:
            continue

        eff_to_unit = to_unit if allow_unit_override else ""
        eff_amt = amt if allow_unit_override else None

        for _cand_raw, lower_name in clean_candidates:
            if not eff_to_unit and eff_amt is None:
                if rep_lower in lower_name:
                    return None
            if excls and any(excl in lower_name for excl in excls):
                continue
            matched = (
                lower_name == key_lower
                or pat.search(lower_name) is not None
                or (len(key_lower) >= 4 and key_lower in lower_name)
            )
            if not matched:
                continue

            name_unchanged = rep_lower == lower_name
            unit_unchanged = (not eff_to_unit) or (eff_to_unit == source_unit)
            amt_unchanged = eff_amt is None
            if name_unchanged and unit_unchanged and amt_unchanged:
                continue

            badge = _format_sub_badge(key_clean, rep_clean, source_unit, eff_to_unit, eff_amt)
            return rep_clean, eff_to_unit, eff_amt, badge

    return None


def apply_substitutions(
    name: str,
    substitutions: dict[str, Any] | None,
) -> tuple[str, tuple[str, str] | None]:
    """Apply configured household substitutions (e.g. gluten-free swaps).

    Returns (possibly_substituted_name, (original_key, replacement) | None).
    """
    if not name or not substitutions:
        return name, None
    hit = _match_substitution_rule((name,), "", substitutions, allow_unit_override=False)
    if hit is None:
        return name, None
    return hit[0], hit[3]


@lru_cache(maxsize=256)
def _compile_pantry_matcher(
    pantry_entries: tuple[str, ...],
) -> tuple[frozenset[str], frozenset[str], re.Pattern[str] | None]:
    cleaned = [e.strip().lower() for e in pantry_entries if e and e.strip()]
    if not cleaned:
        return frozenset(), frozenset(), None
    exact_set = frozenset(cleaned)
    safe_compounds: set[str] = set()
    for e_lower in exact_set:
        safe_compounds |= _SAFE_PANTRY_COMPOUNDS.get(e_lower, set())
    pattern = re.compile(
        rf"(?<![a-zäöüß])(?:{'|'.join(re.escape(e) for e in cleaned)})(?![a-zäöüß])"
    )
    return exact_set, frozenset(safe_compounds), pattern


@lru_cache(maxsize=8192)
def _matches_pantry_cached(lower: str, pantry_entries: tuple[str, ...]) -> bool:
    if lower in ("salz und pfeffer", "salz & pfeffer"):
        lower_set = {x.lower().strip() for x in pantry_entries}
        if "salz" in lower_set or "pfeffer" in lower_set:
            return True

    exact_set, safe_compounds, pattern = _compile_pantry_matcher(pantry_entries)
    if lower in exact_set or lower in safe_compounds:
        return True
    if pattern is not None and pattern.search(lower) is not None:
        return True
    return False


def _matches_pantry_list(canonical_name: str, pantry_items: list[str]) -> bool:
    """Check if an ingredient matches any configured pantry entry."""
    lower = canonical_name.lower().strip()
    if not lower or not pantry_items:
        return False
    return _matches_pantry_cached(lower, tuple(pantry_items))


_SORTED_BUILTIN_FP_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = tuple(
    (map_key, cat, re.compile(rf"(?<![a-zäöüß]){re.escape(map_key)}(?![a-zäöüß])"))
    for map_key, (cat, _prod) in sorted(
        BUILTIN_FLASCHENPOST_MAP.items(), key=lambda kv: len(kv[0]), reverse=True
    )
    if len(map_key) >= 4
)


@lru_cache(maxsize=4096)
def _resolve_fp_category_builtin(canonical_name: str, key: str) -> tuple[str | None, str]:
    if key in BUILTIN_FLASCHENPOST_MAP:
        return BUILTIN_FLASCHENPOST_MAP[key]

    for _map_key, cat, pat in _SORTED_BUILTIN_FP_PATTERNS:
        if pat.search(key):
            return cat, canonical_name

    # Heuristic fallback by German keywords
    if any(w in key for w in ("käse", "mozzarella", "parmesan", "feta", "gouda")):
        return "Käse", canonical_name
    if any(w in key for w in ("hähnchen", "pute", "rind", "schwein", "lachs", "fisch", "wurst", "hack")):
        return "Fleisch & Fisch", canonical_name
    if any(w in key for w in ("milch", "joghurt", "quark", "sahne", "butter")):
        return "Eier & Molkerei", canonical_name
    if any(w in key for w in ("nudeln", "spaghetti", "penne", "fusilli", "tagliatelle")):
        return "Nudeln & Kartoffelprodukte", canonical_name
    if any(w in key for w in ("reis", "linsen", "couscous", "quinoa", "bulgur")):
        return "Reis & Getreide", canonical_name

    return None, canonical_name


def resolve_flaschenpost_mapping(
    canonical_name: str,
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[str | None, str, int | None, bool]:
    """Resolve (category, product_name, pinned_article_id, not_available) using cache first."""
    key = canonical_name.strip().lower()
    if ingredient_cache and key in ingredient_cache:
        cached = ingredient_cache[key]
        cat = str(cached.get("category") or "").strip() or None
        prod = str(cached.get("product") or "").strip() or canonical_name
        raw_aid = cached.get("article_id")
        aid: int | None = None
        if raw_aid is not None and str(raw_aid).strip() != "":
            try:
                aid = int(raw_aid)
            except (TypeError, ValueError):
                aid = None
        not_avail = bool(cached.get("not_available", False))
        return cat, prod, aid, not_avail

    cat, prod = _resolve_fp_category_builtin(canonical_name, key)
    return cat, prod, None, False


def resolve_flaschenpost_category(
    canonical_name: str,
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[str | None, str]:
    """Resolve (category, product_name) using cache first, then built-in dictionary."""
    key = canonical_name.strip().lower()
    if ingredient_cache and key in ingredient_cache:
        cached = ingredient_cache[key]
        cat = str(cached.get("category") or "").strip() or None
        prod = str(cached.get("product") or "").strip() or canonical_name
        return cat, prod

    return _resolve_fp_category_builtin(canonical_name, key)


@lru_cache(maxsize=8192)
def _parse_raw_ingredient_parts(
    is_str: bool, first: str, second: str
) -> tuple[str, float | None, str, str] | None:
    """Cached pure parsing of (raw_display, qty, unit, cleaned) from string or (name, description)."""
    if is_str:
        raw_text = first.strip()
        if not raw_text:
            return None
        match = _LEADING_QTY_RE.match(raw_text)
        if match:
            qty_str = match.group("qty")
            unit_raw = match.group("unit")
            name_raw = match.group("name")
            norm_u = _normalize_unit(unit_raw)
            if unit_raw and norm_u not in _UNIT_VALUES_SET:
                name_raw = f"{unit_raw} {name_raw}"
                unit_raw = ""
        else:
            qty_str = ""
            unit_raw = ""
            name_raw = raw_text
        raw_display = raw_text
    else:
        name_raw = first.strip()
        desc_raw = second.strip()
        if not name_raw:
            return None
        raw_display = f"{desc_raw} {name_raw}".strip() if desc_raw else name_raw
        qty_str = ""
        unit_raw = ""
        if desc_raw:
            m_desc = _DESC_QTY_UNIT_RE.match(desc_raw)
            if m_desc:
                qty_str = m_desc.group("qty") or ""
                unit_raw = m_desc.group("unit") or ""
                rest = (m_desc.group("rest") or "").strip()
                if rest and not unit_raw:
                    unit_raw = rest

    qty = _parse_number(qty_str)
    unit = _normalize_unit(unit_raw)

    if "(" in raw_display and (unit in _CONTAINER_UNITS or unit == "" or unit == "stk"):
        paren_match = _PAREN_WEIGHT_RE.search(raw_display)
        if paren_match:
            p_amt = _parse_number(paren_match.group("amt"))
            p_unit = _normalize_unit(paren_match.group("unit"))
            if p_amt is not None and p_unit in ("g", "kg", "ml", "l"):
                multiplier = qty if (qty is not None and unit in _CONTAINER_UNITS) else 1.0
                qty = p_amt * multiplier
                unit = p_unit

    cleaned = clean_ingredient_name(name_raw)
    if not cleaned:
        return None
    return raw_display, qty, unit, cleaned


def parse_ingredient_entry(
    raw_item: dict[str, Any] | str,
    *,
    scale_factor: float = 1.0,
    substitutions: dict[str, Any] | None = None,
    pantry_config: dict[str, list[str]] | None = None,
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
) -> NormalizedIngredient | None:
    """Parse, clean, scale, and normalize a single Cookidoo ingredient."""
    if isinstance(raw_item, str):
        parsed_parts = _parse_raw_ingredient_parts(True, raw_item, "")
    else:
        parsed_parts = _parse_raw_ingredient_parts(
            False,
            str(raw_item.get("name") or ""),
            str(raw_item.get("description") or ""),
        )
    if parsed_parts is None:
        return None
    raw_display, qty, unit, cleaned = parsed_parts
    canon_pre = canonicalize_ingredient_name(cleaned)
    lower_canon_pre = canon_pre.lower()

    # Handle trace units (TL, EL, Prise, Messerspitze)
    is_trace = False
    el_equiv = 0.0
    if unit in _TRACE_UNITS:
        sub_hit = _match_substitution_rule(
            (cleaned, canon_pre), "", substitutions, allow_unit_override=False
        )
        if sub_hit is not None:
            canonical = canonicalize_ingredient_name(sub_hit[0])
            sub_applied = sub_hit[3]
        else:
            canonical = canon_pre
            sub_applied = None

        is_trace = True
        base_qty = (qty if qty is not None else 1.0) * scale_factor
        if unit == "el":
            el_equiv = base_qty
        elif unit == "tl":
            el_equiv = base_qty / 3.0
        # Keep amount/unit for potential threshold promotion (e.g. >= 4 EL Tomatenmark)
        final_amount = round(base_qty, 2)
        final_unit = "trace"
    else:
        base_qty = (qty if qty is not None else 1.0) * scale_factor

        # Container default fallback if no explicit weight was found
        if unit in _CONTAINER_UNITS:
            if lower_canon_pre in CONTAINER_DEFAULTS:
                def_amt, def_unit = CONTAINER_DEFAULTS[lower_canon_pre]
                base_qty = base_qty * def_amt
                unit = def_unit
            else:
                unit = "stk"

        # Normalize kg -> g, l -> ml
        if unit == "kg":
            base_qty *= 1000.0
            unit = "g"
        elif unit == "l":
            base_qty *= 1000.0
            unit = "ml"

        source_unit = "g" if unit == "g" else "ml" if unit == "ml" else "stk"
        sub_hit = _match_substitution_rule(
            (cleaned, canon_pre), source_unit, substitutions, allow_unit_override=True
        )
        unit_forced = False
        if sub_hit is not None:
            substituted_name, rule_unit, rule_amount, sub_applied = sub_hit
            canonical = canonicalize_ingredient_name(substituted_name)
            lower_canon = canonical.lower()
            if rule_amount is not None:
                if source_unit == "stk":
                    base_qty = base_qty * rule_amount
                else:
                    base_qty = rule_amount * scale_factor
                unit_forced = True
            if rule_unit:
                unit = rule_unit
                unit_forced = True
            elif rule_amount is not None:
                unit = source_unit
        else:
            sub_applied = None
            canonical = canon_pre
            lower_canon = lower_canon_pre

        if not unit_forced:
            # Convert Cookidoo liquid weights (g) to ml
            if unit == "g" and lower_canon in LIQUID_GRAM_EQUIVALENTS:
                unit = "ml"

            # Piece heuristics
            if unit in ("", "stk", "zehe", "bund", "zweig", "stiel", "kopf", "stange", "scheibe", "handvoll", "blatt"):
                if lower_canon in COUNT_ITEMS:
                    canonical = COUNT_ITEMS[lower_canon]
                    lower_canon = canonical.lower()
                    final_amount = float(max(1, math.ceil(base_qty)))
                    final_unit = "stk"
                elif lower_canon in PIECE_TO_GRAMS and unit in ("", "stk"):
                    grams_per_piece, canon_plural = PIECE_TO_GRAMS[lower_canon]
                    canonical = canon_plural
                    lower_canon = canonical.lower()
                    final_amount = round(base_qty * grams_per_piece, 1)
                    final_unit = "g"
                else:
                    final_amount = float(max(1, math.ceil(base_qty)))
                    final_unit = "stk"
            elif unit in ("g", "ml"):
                final_amount = round(base_qty, 1)
                final_unit = unit
            else:
                final_amount = float(max(1, math.ceil(base_qty)))
                final_unit = "stk"
        else:
            if unit in ("g", "ml"):
                final_amount = round(base_qty, 1)
                final_unit = unit
            else:
                final_amount = float(max(1, math.ceil(base_qty)))
                final_unit = "stk"

    # Pantry classification
    pantry_cfg = pantry_config or {}
    always_ignore = pantry_cfg.get("always_ignore", [])
    check_at_home = pantry_cfg.get("check_at_home", [])

    if _matches_pantry_list(canonical, always_ignore):
        bucket = "always_ignore"
    elif is_trace:
        bucket = "always_ignore"
    elif _matches_pantry_list(canonical, check_at_home):
        bucket = "pantry_check"
    else:
        bucket = "to_buy"

    category, product, pinned_aid, not_avail = resolve_flaschenpost_mapping(
        canonical, ingredient_cache
    )

    return NormalizedIngredient(
        raw_name=raw_display,
        canonical_name=canonical,
        amount=final_amount,
        unit=final_unit,
        pantry_bucket=bucket,
        category=category,
        product=product,
        substitution=sub_applied,
        is_trace=is_trace,
        el_equivalent=el_equiv,
        article_id=pinned_aid,
        not_available=not_avail,
    )


def _format_number_de(val: float) -> str:
    """Format number in German style without unnecessary trailing zeros."""
    if abs(val - round(val)) < 1e-6:
        return str(round(val))
    formatted = f"{val:.2f}".rstrip("0").rstrip(".")
    return formatted.replace(".", ",")


def format_amount_display(amount: float, unit: str) -> str:
    """Format aggregated amount + unit for display and Flaschenpost item syntax."""
    if unit == "g":
        if amount >= 1000.0:
            kg = round(amount / 1000.0, 2)
            return f"{_format_number_de(kg)}kg"
        return f"{round(amount)}g"
    if unit == "ml":
        if amount >= 1000.0:
            liters = round(amount / 1000.0, 2)
            return f"{_format_number_de(liters)}L"
        return f"{round(amount)}ml"
    if unit == "stk":
        return str(max(1, round(amount)))
    return ""


def format_flaschenpost_item(
    amount: float,
    unit: str,
    category: str | None,
    product: str,
    *,
    article_id: int | None = None,
) -> str:
    """Format item in exact `flaschenpost` shopping list syntax (with optional #article_id SKU pin)."""
    amt_str = format_amount_display(amount, unit)
    target = f"{category}::{product}" if category else product
    base = f"{amt_str} {target}" if amt_str else target
    if article_id is not None:
        return f"{base} #{int(article_id)}"
    return base


# ---------------------------------------------------------------------------
# Virtual Pantry ("Virtuelle Pantry / Resteverwertung") helpers
# ---------------------------------------------------------------------------


def _vp_compact_key(name: str) -> str:
    """Return compact comparison key ignoring whitespace, hyphens, and underscores."""
    return _VP_COMPACT_RE.sub("", (name or "").strip().lower())


def _vp_compact_variants(name: str) -> tuple[str, ...]:
    """Return compact fallback key variants (including optional trailing -s/-n strip)."""
    base = _vp_compact_key(name)
    if not base:
        return ()
    if len(base) >= 5 and base.endswith(("s", "n")):
        return (base, base[:-1])
    return (base,)


def normalize_virtual_pantry_unit(
    name: str, amount: float, raw_unit: str
) -> tuple[str, float, str]:
    """Canonicalize name + unit/amount for virtual pantry storage and recipe matching."""
    cleaned = clean_ingredient_name(name) or str(name or "").strip()
    canonical = canonicalize_ingredient_name(cleaned)
    raw_u = str(raw_unit or "").strip().lower()
    if raw_u in ("count", "unit", "stueck", "stück", "stk", "stck", "st", ""):
        u = "stk"
    else:
        u = _normalize_unit(raw_u)
    amt = max(0.0, float(amount or 0.0))
    if u == "kg":
        amt *= 1000.0
        u = "g"
    elif u == "l":
        amt *= 1000.0
        u = "ml"
    if u not in ("g", "ml", "stk"):
        u = "stk"
    if u == "g" and canonical.lower() in LIQUID_GRAM_EQUIVALENTS:
        u = "ml"
    if u == "stk":
        amt = float(round(amt)) if abs(amt - round(amt)) < 1e-6 else round(amt, 2)
    else:
        amt = round(amt, 1)
    return canonical, amt, u


def apply_virtual_pantry_reserve(
    amount: float, unit: str, reserve_pct: float = 20.0
) -> tuple[float, float]:
    """Subtract household reserve % from gross amount, returning (usable, reserve_amount)."""
    pct = max(0.0, min(90.0, float(reserve_pct)))
    gross = max(0.0, float(amount or 0.0))
    reserve_amt = gross * (pct / 100.0)
    raw_usable = max(0.0, gross - reserve_amt)
    if unit == "stk":
        usable = (
            float(max(0, math.floor(raw_usable + 1e-6)))
            if pct > 0
            else round(raw_usable, 2)
        )
        return usable, round(reserve_amt, 2)
    return round(raw_usable, 1), round(reserve_amt, 1)


def _vp_min_threshold(unit: str) -> float:
    return 1.0 if unit == "stk" else 5.0


def is_vp_entry_eligible_for_week(
    entry: dict[str, Any], target_week_start: str | None
) -> bool:
    """Return True if a Virtual Pantry entry is available for target_week_start.

    Entries without ``source_week_start`` represent existing household leftovers and are
    immediately eligible in every week. Entries tagged with ``source_week_start`` only
    become eligible in strictly later weeks (``target_week_start > source_week_start``)
    so a week never consumes surplus created by its own orders.
    """
    if not isinstance(entry, dict):
        return False
    src_ws = str(entry.get("source_week_start") or "").strip()[:10]
    if not src_ws:
        return True
    target_ws = str(target_week_start or "").strip()[:10]
    if not target_ws:
        return True
    return target_ws > src_ws


def filter_virtual_pantry_for_week(
    virtual_pantry: list[dict[str, Any]] | None,
    target_week_start: str | None,
) -> list[dict[str, Any]]:
    """Return subset of Virtual Pantry entries eligible for ``target_week_start``."""
    return [
        entry
        for entry in (virtual_pantry or [])
        if isinstance(entry, dict) and is_vp_entry_eligible_for_week(entry, target_week_start)
    ]


def normalize_virtual_pantry_input(
    name: str,
    amount: float,
    unit: str,
    *,
    deduct_reserve: bool = False,
    reserve_pct: float = 20.0,
    item_id: str | None = None,
    source: str = "manual",
    source_week_start: str | None = None,
    source_item_key: str | None = None,
    manual_override: bool = False,
    note: str | None = None,
    created_at: str | None = None,
    updated_at: str | None = None,
) -> dict[str, Any]:
    """Build normalized virtual pantry entry dict with optional upfront reserve deduction."""
    canonical, norm_amt, norm_unit = normalize_virtual_pantry_unit(name, amount, unit)
    if norm_unit == "stk":
        gross = float(round(norm_amt)) if abs(norm_amt - round(norm_amt)) < 1e-6 else round(norm_amt, 2)
    else:
        gross = round(norm_amt, 1)

    if deduct_reserve and float(reserve_pct) > 0:
        eff_pct = max(0.0, min(90.0, float(reserve_pct)))
        usable, reserve_amt = apply_virtual_pantry_reserve(gross, norm_unit, eff_pct)
    else:
        eff_pct = 0.0
        reserve_amt = 0.0
        usable = gross

    if usable <= 0:
        disp = "0 Stk." if norm_unit == "stk" else f"0{norm_unit}"
    else:
        disp = format_amount_display(usable, norm_unit)
        if norm_unit == "stk":
            disp = f"{disp} Stk."

    src_ws = str(source_week_start or "").strip()[:10] or None
    src_ik = str(source_item_key or "").strip() or None

    return {
        "id": item_id or uuid4().hex[:12],
        "canonical_name": canonical,
        "name": (str(name or "").strip() or canonical),
        "amount": usable,
        "gross_amount": gross,
        "reserve_pct": round(eff_pct, 1),
        "reserve_amount": reserve_amt,
        "unit": norm_unit,
        "display_amount": disp,
        "source": source,
        "source_week_start": src_ws,
        "source_item_key": src_ik,
        "manual_override": bool(manual_override),
        "note": (str(note).strip() if note else None) or None,
        "created_at": created_at,
        "updated_at": updated_at,
    }


def compute_item_pack_leftover(
    item: dict[str, Any],
    *,
    reserve_pct: float = 20.0,
) -> dict[str, Any] | None:
    """Compute post-reserve usable leftover created when buying whole Flaschenpost packs."""
    if item.get("stock_status") != "in_stock":
        return None
    packs = int(item.get("stock_packs") or 0)
    if packs <= 0:
        return None
    needed = float(item.get("amount") or 0.0)
    unit = str(item.get("unit") or "").strip().lower()
    if needed <= 0 or unit not in ("g", "ml", "stk"):
        return None

    per_pack: float | None = None
    expected_norms = (
        {"weight_g", "g"}
        if unit == "g"
        else {"volume_ml", "ml"}
        if unit == "ml"
        else {"unit", "stk", "stück", "stueck", "count"}
    )
    for ca in item.get("stock_custom_amounts") or []:
        if not isinstance(ca, dict):
            continue
        u_norm = str(ca.get("unit_normalized") or ca.get("unit") or "").strip().lower()
        u_raw = str(ca.get("unit") or "").strip().lower()
        if u_norm in expected_norms or u_raw in expected_norms:
            try:
                ca_amt = float(ca.get("amount") or 0.0)
            except (TypeError, ValueError):
                ca_amt = 0.0
            if ca_amt > 0:
                per_pack = ca_amt
                break

    if per_pack is None:
        if unit == "g":
            raw_w = item.get("stock_package_weight_g")
            if raw_w is not None:
                try:
                    if float(raw_w) > 0:
                        per_pack = float(raw_w)
                except (TypeError, ValueError):
                    per_pack = None
        elif unit == "ml":
            raw_v = item.get("stock_package_volume_ml")
            if raw_v is not None:
                try:
                    if float(raw_v) > 0:
                        per_pack = float(raw_v)
                except (TypeError, ValueError):
                    per_pack = None
        elif unit == "stk":
            raw_pc = item.get("stock_piece_count")
            try:
                pc = float(raw_pc) if raw_pc is not None else 1.0
            except (TypeError, ValueError):
                pc = 1.0
            if pc > 0:
                per_pack = pc

    if per_pack is None or per_pack <= 0:
        return None

    delivered_total = float(packs) * float(per_pack)
    if delivered_total <= needed + 0.01:
        return None

    pct = max(0.0, min(90.0, float(reserve_pct)))
    surplus_pct = ((delivered_total - needed) / delivered_total) * 100.0
    if surplus_pct <= pct + 1e-9:
        return None

    reserve_amt = delivered_total * (pct / 100.0)
    raw_usable = delivered_total - needed - reserve_amt
    if raw_usable <= 0:
        return None

    if unit == "stk":
        usable = float(max(0, math.floor(raw_usable + 1e-6)))
    else:
        usable = round(max(0.0, raw_usable), 1)

    if usable < _vp_min_threshold(unit):
        return None

    disp = format_amount_display(usable, unit)
    if unit == "stk":
        disp = f"{disp} Stk."
    return {
        "canonical_name": str(item.get("canonical_name") or item.get("product") or ""),
        "amount": usable,
        "unit": unit,
        "display_amount": disp,
        "gross_amount": round(delivered_total, 1) if unit in ("g", "ml") else round(delivered_total, 2),
        "used_amount": round(needed, 1) if unit in ("g", "ml") else round(needed, 2),
        "reserve_pct": round(pct, 1),
        "reserve_amount": round(reserve_amt, 1) if unit in ("g", "ml") else round(reserve_amt, 2),
        "surplus_pct": round(surplus_pct, 1),
    }


def build_virtual_pantry_map(
    virtual_pantry: list[dict[str, Any]] | None,
    *,
    target_week_start: str | None = None,
) -> dict[str, Any]:
    """Build fast lookup structure for virtual pantry matching and depletion."""
    entries: dict[str, dict[str, Any]] = {}
    exact: dict[tuple[str, str], str] = {}
    compact: dict[tuple[str, str], str] = {}

    for raw in virtual_pantry or []:
        if not is_vp_entry_eligible_for_week(raw, target_week_start):
            continue
        try:
            amt = float(raw.get("amount") or 0.0)
        except (TypeError, ValueError):
            continue
        if amt <= 0.01:
            continue
        raw_name = str(raw.get("canonical_name") or raw.get("name") or "").strip()
        if not raw_name:
            continue
        canon, norm_amt, unit = normalize_virtual_pantry_unit(
            raw_name, amt, str(raw.get("unit") or "stk")
        )
        if norm_amt <= 0.01:
            continue
        canon_lower = canon.lower()
        entry_key = f"{canon_lower}::{unit}"
        vid = str(raw.get("id") or "")

        if entry_key not in entries:
            entries[entry_key] = {
                "key": entry_key,
                "id": vid,
                "ids": [vid] if vid else [],
                "sources": [{"id": vid, "amount": norm_amt}] if vid else [],
                "canonical_name": canon,
                "canon_lower": canon_lower,
                "unit": unit,
                "initial_amount": norm_amt,
                "remaining_amount": norm_amt,
                "used_amount": 0.0,
            }
            exact[(canon_lower, unit)] = entry_key
            for variant in _vp_compact_variants(canon_lower):
                compact.setdefault((variant, unit), entry_key)
        else:
            ex = entries[entry_key]
            ex["initial_amount"] = round(ex["initial_amount"] + norm_amt, 2)
            ex["remaining_amount"] = round(ex["remaining_amount"] + norm_amt, 2)
            if vid:
                if vid not in ex["ids"]:
                    ex["ids"].append(vid)
                ex["sources"].append({"id": vid, "amount": norm_amt})

    return {
        "entries": entries,
        "exact": exact,
        "compact": compact,
    }


def match_virtual_pantry_entry(
    vp_map: dict[str, Any], canonical_name: str, unit: str
) -> dict[str, Any] | None:
    """Match an ingredient (canonical_name, unit) against built virtual pantry map."""
    entries: dict[str, dict[str, Any]] = vp_map.get("entries") or {}
    if not entries:
        return None
    exact: dict[tuple[str, str], str] = vp_map.get("exact") or {}
    compact: dict[tuple[str, str], str] = vp_map.get("compact") or {}

    canon_lower = (canonical_name or "").strip().lower()
    u = str(unit or "").strip().lower()
    if not canon_lower or u not in ("g", "ml", "stk"):
        return None

    # 1. Exact (canonical_lower, unit)
    key = exact.get((canon_lower, u))
    if key and key in entries:
        return entries[key]

    # 2. Liquid g <-> ml compatibility
    if u in ("g", "ml") and canon_lower in LIQUID_GRAM_EQUIVALENTS:
        swap_u = "ml" if u == "g" else "g"
        key = exact.get((canon_lower, swap_u))
        if key and key in entries:
            return entries[key]

    # 3. Compound/spacing fallback (e.g. "Schweine Steak" <-> "Schweinesteak")
    variants = _vp_compact_variants(canon_lower)
    for var in variants:
        key = compact.get((var, u))
        if key and key in entries:
            return entries[key]
    if u in ("g", "ml") and canon_lower in LIQUID_GRAM_EQUIVALENTS:
        swap_u = "ml" if u == "g" else "g"
        for var in variants:
            key = compact.get((var, swap_u))
            if key and key in entries:
                return entries[key]

    return None


def aggregate_week_ingredients(
    slots: list[dict[str, Any]],
    *,
    taste_profile: dict[str, Any],
    pantry_config: dict[str, list[str]],
    ingredient_cache: dict[str, dict[str, Any]] | None = None,
    previous_checked_map: dict[str, bool] | None = None,
    previous_items_map: dict[str, dict[str, Any]] | None = None,
    virtual_pantry: list[dict[str, Any]] | None = None,
    week_start: str | None = None,
) -> dict[str, Any]:
    """Aggregate, scale, substitute, and classify ingredients across planned week slots.

    Returns:
      {
        "to_buy": [...],
        "pantry_check": [...],
        "ignored": [...],
        "pantry_covered": [...],
        "virtual_pantry_usage": [...],
        "slot_substitutions": {day_key: ["Nudeln → GF Nudeln", ...]}
      }
    """
    substitutions = dict(taste_profile.get("substitutions") or {})
    default_portions = int(taste_profile.get("default_portions") or 2)
    raw_reserve_pct = taste_profile.get("virtual_pantry_reserve_pct")
    reserve_pct = float(raw_reserve_pct if raw_reserve_pct is not None else 20.0)
    prev_checked = previous_checked_map or {}

    # Keyed by (canonical_lower, unit) so same ingredient in g + stk stays distinct unless merged
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    trace_totals: dict[str, dict[str, Any]] = {}
    slot_substitutions: dict[str, list[str]] = {}

    for slot in slots:
        recipe = slot.get("recipe")
        if not recipe:
            continue
        day_key = str(slot.get("day_key") or "")
        day_short = str(slot.get("day_short") or day_key.upper())
        recipe_portions = int(recipe.get("portions") or default_portions or 2)
        target_portions = int(slot.get("portions_override") or default_portions or 2)
        scale_factor = (
            float(target_portions) / float(recipe_portions)
            if recipe_portions > 0
            else 1.0
        )

        day_subs: list[str] = []
        for raw_ing in recipe.get("ingredients") or []:
            parsed = parse_ingredient_entry(
                raw_ing,
                scale_factor=scale_factor,
                substitutions=substitutions,
                pantry_config=pantry_config,
                ingredient_cache=ingredient_cache,
            )
            if parsed is None:
                continue

            if parsed.substitution:
                orig_k, rep_v = parsed.substitution
                label = f"{orig_k} → {rep_v}"
                if label not in day_subs:
                    day_subs.append(label)

            canon_key = parsed.canonical_name.lower()

            if parsed.is_trace:
                # Track trace amounts separately so e.g. >= 4 EL Tomatenmark promotes to 1 item
                t_entry = trace_totals.setdefault(
                    canon_key,
                    {
                        "canonical_name": parsed.canonical_name,
                        "el_equiv": 0.0,
                        "pantry_bucket": parsed.pantry_bucket,
                        "category": parsed.category,
                        "product": parsed.product,
                        "source_days": [],
                        "raw_sources": [],
                        "substitution": parsed.substitution,
                        "article_id": parsed.article_id,
                        "not_available": parsed.not_available,
                    },
                )
                t_entry["el_equiv"] += parsed.el_equivalent
                if day_short and day_short not in t_entry["source_days"]:
                    t_entry["source_days"].append(day_short)
                if parsed.raw_name not in t_entry["raw_sources"]:
                    t_entry["raw_sources"].append(parsed.raw_name)
                continue

            g_key = (canon_key, parsed.unit)
            if g_key not in grouped:
                grouped[g_key] = {
                    "item_key": f"{canon_key}::{parsed.unit}",
                    "canonical_name": parsed.canonical_name,
                    "amount": 0.0,
                    "unit": parsed.unit,
                    "pantry_bucket": parsed.pantry_bucket,
                    "category": parsed.category,
                    "product": parsed.product,
                    "source_days": [],
                    "raw_sources": [],
                    "substitution": (
                        f"{parsed.substitution[0]} → {parsed.substitution[1]}"
                        if parsed.substitution
                        else None
                    ),
                    "article_id": parsed.article_id,
                    "not_available": parsed.not_available,
                }
            entry = grouped[g_key]
            entry["amount"] = round(entry["amount"] + parsed.amount, 2)
            if day_short and day_short not in entry["source_days"]:
                entry["source_days"].append(day_short)
            if parsed.raw_name not in entry["raw_sources"]:
                entry["raw_sources"].append(parsed.raw_name)

        if day_subs:
            slot_substitutions[day_key] = day_subs

    # Promote trace ingredients that exceed threshold (e.g. >= 4 EL Tomatenmark)
    always_ignore_list = pantry_config.get("always_ignore", [])
    check_home_list = pantry_config.get("check_at_home", [])
    for canon_key, t_entry in trace_totals.items():
        if t_entry["el_equiv"] >= 4.0 and not _matches_pantry_list(
            t_entry["canonical_name"], always_ignore_list
        ):
            bucket = (
                "pantry_check"
                if _matches_pantry_list(t_entry["canonical_name"], check_home_list)
                else "to_buy"
            )
            g_key = (canon_key, "stk")
            if g_key in grouped:
                grouped[g_key]["amount"] += 1.0
            else:
                grouped[g_key] = {
                    "item_key": f"{canon_key}::stk",
                    "canonical_name": t_entry["canonical_name"],
                    "amount": 1.0,
                    "unit": "stk",
                    "pantry_bucket": bucket,
                    "category": t_entry["category"],
                    "product": t_entry["product"],
                    "source_days": t_entry["source_days"],
                    "raw_sources": t_entry["raw_sources"],
                    "substitution": (
                        f"{t_entry['substitution'][0]} → {t_entry['substitution'][1]}"
                        if t_entry["substitution"]
                        else None
                    ),
                    "article_id": t_entry.get("article_id"),
                    "not_available": bool(t_entry.get("not_available", False)),
                }
        else:
            # Keep in ignored accordion for transparency
            g_key = (canon_key, "trace")
            grouped[g_key] = {
                "item_key": f"{canon_key}::trace",
                "canonical_name": t_entry["canonical_name"],
                "amount": 0.0,
                "unit": "trace",
                "pantry_bucket": "always_ignore",
                "category": t_entry["category"],
                "product": t_entry["product"],
                "source_days": t_entry["source_days"],
                "raw_sources": t_entry["raw_sources"],
                "substitution": None,
                "article_id": t_entry.get("article_id"),
                "not_available": bool(t_entry.get("not_available", False)),
            }

    to_buy: list[dict[str, Any]] = []
    pantry_check: list[dict[str, Any]] = []
    ignored: list[dict[str, Any]] = []
    pantry_covered: list[dict[str, Any]] = []

    vp_map = build_virtual_pantry_map(virtual_pantry, target_week_start=week_start)
    prev_items = previous_items_map or {}
    cache_map = ingredient_cache or {}

    for entry in sorted(grouped.values(), key=lambda x: x["canonical_name"].lower()):
        item_key = entry["item_key"]
        prev_item = prev_items.get(item_key)
        cache_entry = cache_map.get(entry["canonical_name"].lower())
        if not isinstance(cache_entry, dict):
            cache_entry = {}

        total_needed = float(entry["amount"])
        entry_amount = total_needed
        unit = str(entry["unit"])

        vp_used = 0.0
        vp_id: str | None = None
        vp_item_name: str | None = None
        if (
            entry["pantry_bucket"] in ("to_buy", "pantry_check")
            and total_needed > 0
            and unit in ("g", "ml", "stk")
            and vp_map["entries"]
        ):
            vp_hit = match_virtual_pantry_entry(vp_map, entry["canonical_name"], unit)
            if vp_hit is not None and vp_hit["remaining_amount"] > 0.01:
                deduct = min(total_needed, float(vp_hit["remaining_amount"]))
                deduct = round(deduct, 2) if unit == "stk" else round(deduct, 1)
                if deduct > 0:
                    vp_used = deduct
                    vp_id = vp_hit.get("id") or None
                    vp_item_name = str(vp_hit["canonical_name"])
                    vp_hit["remaining_amount"] = round(
                        max(0.0, float(vp_hit["remaining_amount"]) - deduct), 2
                    )
                    vp_hit["used_amount"] = round(float(vp_hit["used_amount"]) + deduct, 2)
                    entry_amount = max(0.0, total_needed - deduct)
                    entry_amount = round(entry_amount, 2) if unit == "stk" else round(entry_amount, 1)

        if vp_used > 0 and entry_amount <= 0.01:
            used_disp = format_amount_display(vp_used, unit)
            if unit == "stk":
                used_disp = f"{used_disp} Stk."
            pantry_covered.append(
                {
                    "item_key": item_key,
                    "canonical_name": entry["canonical_name"],
                    "amount": total_needed,
                    "unit": unit,
                    "display_amount": format_amount_display(total_needed, unit),
                    "pantry_bucket": entry["pantry_bucket"],
                    "category": entry["category"],
                    "product": entry["product"],
                    "source_days": entry["source_days"],
                    "raw_sources": entry["raw_sources"],
                    "substitution": entry["substitution"],
                    "virtual_pantry_used": vp_used,
                    "virtual_pantry_total_needed": total_needed,
                    "virtual_pantry_used_display": used_disp,
                    "virtual_pantry_id": vp_id,
                    "virtual_pantry_item_name": vp_item_name,
                }
            )
            continue

        amt_disp = format_amount_display(entry_amount, unit)
        default_checked = entry["pantry_bucket"] == "to_buy"
        manual_checked = bool(prev_item.get("manual_checked")) if prev_item else False
        amount_changed = bool(
            prev_item
            and abs(float(prev_item.get("amount") or 0.0) - float(entry_amount)) > 0.01
        )

        stock_fields: dict[str, Any] = {
            "stock_status": "unchecked",
            "stock_article_id": None,
            "stock_price_eur": None,
            "stock_product_name": None,
            "stock_package_desc": None,
            "stock_packs": 1,
            "stock_line_total_eur": None,
            "stock_delivered_display": None,
            "stock_package_weight_g": None,
            "stock_package_volume_ml": None,
            "stock_piece_count": 1,
            "stock_custom_amounts": [],
            "stock_custom_unit_matched": False,
            "stock_image_url": None,
            "stock_product_url": None,
            "stock_categories": [],
            "stock_alternatives": [],
        }

        if entry.get("not_available"):
            stock_fields["stock_status"] = "not_found"
            checked = prev_checked.get(item_key, False) if manual_checked else False
        elif amount_changed:
            # Amount changed (e.g. reduced by Virtual Pantry deduction): keep pinned SKU id only
            # and force re-resolution via Flaschenpost so pack counts & prices are recalculated.
            if entry.get("article_id") is not None:
                stock_fields["stock_article_id"] = int(entry["article_id"])
            checked = prev_checked.get(item_key, default_checked)
        elif entry.get("article_id") is not None or (
            prev_item
            and prev_item.get("stock_status") == "in_stock"
            and prev_item.get("stock_article_id") is not None
        ):
            chosen_aid = (
                int(entry["article_id"])
                if entry.get("article_id") is not None
                else int(prev_item["stock_article_id"])  # type: ignore[index]
            )
            stock_fields["stock_status"] = "in_stock"
            stock_fields["stock_article_id"] = chosen_aid
            if prev_item and prev_item.get("stock_article_id") == chosen_aid:
                for key in (
                    "stock_price_eur",
                    "stock_package_desc",
                    "stock_line_total_eur",
                    "stock_delivered_display",
                    "stock_package_weight_g",
                    "stock_package_volume_ml",
                    "stock_image_url",
                    "stock_product_url",
                ):
                    stock_fields[key] = prev_item.get(key)
                for list_key in ("stock_categories", "stock_alternatives", "stock_custom_amounts"):
                    stock_fields[list_key] = list(prev_item.get(list_key) or [])
                stock_fields["stock_piece_count"] = int(prev_item.get("stock_piece_count") or 1)
                stock_fields["stock_custom_unit_matched"] = bool(
                    prev_item.get("stock_custom_unit_matched", False)
                )
                stock_fields["stock_packs"] = int(prev_item.get("stock_packs") or 1)
            stock_fields["stock_product_name"] = (
                (cache_entry.get("stock_product_name") if entry.get("article_id") is not None else None)
                or (prev_item or {}).get("stock_product_name")
                or (entry["product"] if entry.get("article_id") is not None else None)
            )
            checked = prev_checked.get(item_key, default_checked)
        elif prev_item and prev_item.get("stock_status") == "not_found":
            stock_fields["stock_status"] = "not_found"
            checked = prev_checked.get(item_key, False) if manual_checked else False
        else:
            checked = prev_checked.get(item_key, default_checked)

        fp_string = format_flaschenpost_item(
            entry_amount,
            unit,
            entry["category"],
            entry["product"],
            article_id=stock_fields["stock_article_id"],
        )

        item_obj: dict[str, Any] = {
            "item_key": item_key,
            "canonical_name": entry["canonical_name"],
            "amount": entry_amount,
            "unit": unit,
            "display_amount": amt_disp,
            "category": entry["category"],
            "product": entry["product"],
            "flaschenpost_item": fp_string,
            "pantry_bucket": entry["pantry_bucket"],
            "checked": checked,
            "manual_checked": manual_checked,
            "source_days": entry["source_days"],
            "raw_sources": entry["raw_sources"],
            "substitution": entry["substitution"],
            **stock_fields,
        }
        if vp_used > 0:
            used_disp = format_amount_display(vp_used, unit)
            if unit == "stk":
                used_disp = f"{used_disp} Stk."
            item_obj["virtual_pantry_used"] = vp_used
            item_obj["virtual_pantry_total_needed"] = total_needed
            item_obj["virtual_pantry_used_display"] = used_disp
            item_obj["virtual_pantry_id"] = vp_id
            item_obj["virtual_pantry_item_name"] = vp_item_name
        item_obj["expected_leftover"] = compute_item_pack_leftover(
            item_obj, reserve_pct=reserve_pct
        )

        if entry["pantry_bucket"] == "to_buy":
            to_buy.append(item_obj)
        elif entry["pantry_bucket"] == "pantry_check":
            pantry_check.append(item_obj)
        else:
            ignored.append(item_obj)

    vp_usage: list[dict[str, Any]] = []
    for rem in vp_map["entries"].values():
        used = round(float(rem["used_amount"]), 2)
        if used <= 0:
            continue
        vp_usage.append(
            {
                "id": rem["id"],
                "ids": list(rem["ids"]),
                "sources": list(rem["sources"]),
                "canonical_name": rem["canonical_name"],
                "unit": rem["unit"],
                "used_amount": used,
                "remaining_amount": round(float(rem["remaining_amount"]), 2),
            }
        )

    return {
        "to_buy": to_buy,
        "pantry_check": pantry_check,
        "ignored": ignored,
        "pantry_covered": pantry_covered,
        "virtual_pantry_usage": vp_usage,
        "slot_substitutions": slot_substitutions,
    }
