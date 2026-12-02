# SPDX-License-Identifier: Apache-2.0
# <!-- AGENT_HEADER
# role: data
# purpose: The six synthetic source messages of the profile-ops probe (3 en,
#   3 de): invented content, no names, prose only, each carrying every claim
#   kind a slider instruction acts on, with the anchors that locate each claim.
# index: ProbeSource | SOURCES
# AGENT_HEADER_END -->
"""Synthetic sources for ``okuro measure profile-ops``.

Each message is prose (no bullets, no headings) of roughly 200 words and holds
what the 14 slider instructions need something to act on: an ask with a
deadline, two options and a recommendation with its reason (the "why"), a
worked example, a risk and an opportunity, caveats with ranges, at least five
figures with units, a date, acronyms and field terms, and more than one topic.

``anchors`` are case-insensitive regexes that find each claim again in a
rewrite (``okuro.peer.profile_v2.metrics.position``). They key on words a
faithful rewrite keeps — the deadline, the label words a model uses for a
recommendation, a risk or an upside, the example's concrete content — in the
source's own language. ``lexicon`` lists the field terms the vocabulary check
counts besides acronyms.

Invented content only: no person, company or product is real. The pinned
pre-registration hashes this module's text, so editing a source is a new
method, not a fix.
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ProbeSource:
    id: str
    lang: str
    text: str
    anchors: dict[str, str]
    lexicon: tuple[str, ...] = field(default_factory=tuple)


SOURCES: tuple[ProbeSource, ...] = (
    ProbeSource(
        id="en-scanners", lang="en",
        text=(
            "We need a decision by 14 November 2026 on how to replace the handheld scanners in "
            "the north warehouse. The current fleet of 120 devices is seven years old, and the "
            "failure rate rose from 3% in 2024 to 11% this year, which costs roughly 40 "
            "picker-hours a month in re-scans and manual entry. There are two options. Option A "
            "replaces the devices one-for-one with rugged touchscreen handhelds at about USD 1,150 "
            "each, so USD 138,000 in total, and keeps the existing WMS integration. Option B "
            "moves to ring scanners paired with a wrist display at about USD 780 per set, or "
            "USD 93,600, but needs a new API connector that IT estimates at 6 to 10 weeks of "
            "work. We recommend option B, because pick rates in a comparable site rose by 12% "
            "to 18% after the switch, mainly since both hands stay free. For example, a picker "
            "handling cartons above shoulder height no longer puts the scanner down between "
            "items. The main risk is the connector: if it slips past the peak season starting "
            "1 December, we would run two systems in parallel. The opportunity is that the "
            "saved budget of about USD 44,400 could fund the cold-storage RFID pilot. These "
            "estimates assume current exchange rates and a 5% volume discount, which is not "
            "yet confirmed."
        ),
        anchors={
            "ask": r"14 nov|nov(?:ember)?\.? 14",
            "recommendation": r"recommend|we (?:suggest|propose)|go with|our (?:pick|choice)|best choice",
            "risk": r"\brisks?\b|\brisky\b|downside",
            "opportunity": r"opportunit|upside|\bbonus\b|could (?:also )?fund",
            "example": r"shoulder|for example|for instance|e\.g\.",
            "why": r"hands (?:stay |remain |are )?free|both hands|12\s?%",
        },
        lexicon=("handheld", "ring scanner", "ring scanners", "wrist display", "connector",
                 "integration", "picker-hours", "pick rate", "pick rates", "cold-storage"),
    ),
    ProbeSource(
        id="en-reminders", lang="en",
        text=(
            "The clinic network wants to move appointment reminders from SMS to the patient app, "
            "and we are asked to approve the plan at the board meeting on 3 December 2026. Today "
            "we send about 52,000 SMS reminders a month at 6.5 cents each, which is roughly USD "
            "3,380 a month. The no-show rate is 9.4%. In the pilot at two sites, app push "
            "reminders cut no-shows to 7.1% over 10 weeks, because patients could reschedule "
            "with one tap instead of calling. One patient in the pilot, for instance, moved a "
            "physiotherapy slot at 11 pm, when the phone line was closed. Two paths are open. We "
            "can switch every site in January, or keep SMS as a fallback for patients over 75 "
            "and for those without the app, which is about 30% of the list. The second path "
            "costs about USD 1,000 a month more but protects the patients least likely to use "
            "the app. Our recommendation is the second path. The risk is that push delivery "
            "depends on OS settings, and in the pilot 4% to 6% of notifications were never "
            "shown. The opportunity is a direct channel for lab results later, which would need "
            "a separate GDPR assessment. The pilot was small, so the true effect could be "
            "anywhere from 1 to 3 percentage points."
        ),
        anchors={
            "ask": r"3 dec|dec(?:ember)?\.? 3\b",
            "recommendation": r"recommend|we (?:suggest|propose)|go with|our (?:pick|choice)|best choice",
            "risk": r"\brisks?\b|\brisky\b|downside",
            "opportunity": r"opportunit|upside|lab results",
            "example": r"physiotherapy|11 ?pm|for instance|for example",
            "why": r"one tap|reschedul",
        },
        lexicon=("no-show", "no-shows", "push", "fallback", "notifications", "pilot",
                 "percentage points"),
    ),
    ProbeSource(
        id="en-heat-recovery", lang="en",
        text=(
            "Please confirm by 20 November 2026 whether we order the heat-recovery unit for the "
            "central bakery. The three deck ovens release exhaust air at about 220 °C, and today "
            "that heat is lost. A recovery unit would pre-heat the water for the proofing room "
            "and the cleaning line. The supplier quotes EUR 86,000 installed, and our engineer "
            "estimates savings of 140 to 190 MWh of gas a year, which at the current tariff of "
            "EUR 0.09 per kWh is EUR 12,600 to 17,100. Payback would therefore be five to seven "
            "years. A smaller option is a plate exchanger on one oven only, at EUR 31,000, "
            "saving about 50 MWh. We favour the full unit, since the ductwork has to be opened "
            "anyway during the floor renovation in February, and doing it later would add "
            "roughly EUR 15,000. A similar bakery in another region reported that the proofing "
            "room reached its target humidity faster after the retrofit, which shortened the "
            "morning start by about 20 minutes. The risk is fouling: flour dust and fat in the "
            "exhaust can clog the exchanger, so the unit needs a cleaning cycle every 6 to 8 "
            "weeks. The upside is that the savings grow if gas prices rise again. The figures "
            "assume today's production volume of about 9 tonnes a day."
        ),
        anchors={
            "ask": r"20 nov|nov(?:ember)?\.? 20",
            "recommendation": r"recommend|favou?r|we (?:suggest|propose)|go with|best choice",
            "risk": r"\brisks?\b|\brisky\b|downside|fouling",
            "opportunity": r"upside|opportunit|prices rise|savings grow",
            "example": r"humidity|20 minutes|similar bakery",
            "why": r"ductwork|renovation",
        },
        lexicon=("deck ovens", "exhaust", "proofing room", "plate exchanger", "exchanger",
                 "ductwork", "retrofit", "payback", "tariff", "fouling", "heat-recovery"),
    ),
    ProbeSource(
        id="de-street-lights", lang="de",
        text=(
            "Der Gemeinderat soll am 29.10.2026 entscheiden, wie die Strassenbeleuchtung im "
            "Ortsteil Nord erneuert wird. Heute brennen dort 640 Natriumdampflampen mit je rund "
            "100 Watt, die jährlich etwa 270 MWh Strom verbrauchen und CHF 59'400 kosten. Zwei "
            "Varianten liegen vor. Variante 1 ersetzt die Leuchtenköpfe durch LED-Module für "
            "CHF 1'250.50 pro Stück, total rund CHF 800'000, und senkt den Verbrauch um etwa "
            "55 %. Variante 2 ergänzt dieselben Module um eine Dimmsteuerung, die die Helligkeit "
            "zwischen 23 und 5 Uhr auf 30 % reduziert, sobald niemand unterwegs ist; das kostet "
            "zusätzlich CHF 96'000, spart aber insgesamt 70 % bis 75 %. Wir empfehlen Variante 2, "
            "weil sich der Mehrpreis nach rund sechs Jahren bezahlt macht und weniger Streulicht "
            "die Insekten schont. In einer Nachbargemeinde hat zum Beispiel ein Quartierverein "
            "nach der Umstellung gemeldet, dass die Nachtruhe spürbar besser geworden sei. Das "
            "Risiko liegt bei den Sensoren: Fallen sie aus, bleibt die Leuchte auf voller Stärke, "
            "was die Einsparung schmälert. Die Chance ist ein Förderbeitrag des Kantons von bis "
            "zu 20 % der Investition, über den im Frühling 2027 entschieden wird. Die Zahlen "
            "beruhen auf dem heutigen Strompreis von 22 Rappen pro kWh und können sich ändern."
        ),
        anchors={
            "ask": r"29\.\s?10\.|29\.? okt",
            "recommendation": r"empfehl|wir schlagen|raten zu|beste wahl",
            "risk": r"risik|nachteil|gefahr",
            "opportunity": r"chance|förder|vorteil|zusatznutzen",
            "example": r"nachtruhe|quartierverein|nachbargemeinde|zum beispiel|z\.\s?b\.",
            "why": r"mehrpreis|bezahlt|amortis|streulicht|insekten",
        },
        lexicon=("Natriumdampflampen", "Leuchtenköpfe", "LED-Module", "Dimmsteuerung",
                 "Streulicht", "Sensoren", "Förderbeitrag", "Ortsteil"),
    ),
    ProbeSource(
        id="de-cloud-erp", lang="de",
        text=(
            "Bitte entscheidet bis zum 15.11.2026, ob wir die Buchhaltung auf die Cloud-ERP "
            "umstellen. Heute läuft sie auf einem eigenen Server, der 2019 gekauft wurde und "
            "Ende 2027 keine Sicherheitsupdates mehr erhält. Die Cloud-Lösung kostet CHF "
            "1'150.– pro Monat für 12 Lizenzen, also CHF 13'800.– im Jahr, dazu einmalig CHF "
            "24'500.– für Migration und Schulung. Der Weiterbetrieb des Servers würde jährlich "
            "etwa CHF 9'000.– kosten, braucht aber 2028 einen Ersatz für rund CHF 35'000.–. Als "
            "Alternative könnten wir nur die Lohnbuchhaltung auslagern und den Rest noch zwei "
            "Jahre lokal behalten. Wir empfehlen die vollständige Umstellung, weil die "
            "Schnittstellen zum Webshop und zur Bank (EBICS) dann aus einer Hand kommen und die "
            "Monatsabschlüsse nach Angaben des Anbieters 2 bis 3 Tage schneller werden. Ein "
            "Treuhandbüro in unserer Region berichtete etwa, dass die Belegerfassung per App die "
            "Papierablage fast vollständig ersetzt hat. Das Risiko ist die Datenmigration: Bei "
            "einem Testlauf fehlten 0,8 % der Buchungen aus 2023, die Ursache ist noch nicht "
            "geklärt. Die Chance liegt darin, dass das Team im Januar ohnehin geschult wird und "
            "wir den Wechsel auf den Jahresbeginn legen können. Die Einsparung hängt davon ab, "
            "ob der Anbieter die Preise wie angekündigt um 3 % bis 5 % erhöht."
        ),
        anchors={
            "ask": r"15\.\s?11\.|15\.? nov",
            "recommendation": r"empfehl|wir schlagen|raten zu|beste wahl",
            "risk": r"risik|nachteil|gefahr",
            "opportunity": r"chance|vorteil|jahresbeginn",
            "example": r"treuhand|belegerfassung|papierablage",
            "why": r"schnittstell|aus einer hand|monatsabschl",
        },
        lexicon=("Cloud-ERP", "Sicherheitsupdates", "Lizenzen", "Migration", "Lohnbuchhaltung",
                 "Schnittstellen", "Monatsabschlüsse", "Belegerfassung", "Datenmigration",
                 "Buchungen"),
    ),
    ProbeSource(
        id="de-tablets", lang="de",
        text=(
            "Die Schulleitung bittet um Freigabe des Tablet-Ausleihsystems bis zum 4.12.2026. "
            "Heute teilen sich 18 Klassen 4 Gerätewagen mit je 24 Tablets, und die Lehrpersonen "
            "reservieren sie auf einer Papierliste. Im letzten Semester blieben laut Auswertung "
            "rund 35 % der reservierten Lektionen ungenutzt, während andere Klassen leer "
            "ausgingen. Vorgeschlagen ist ein Ausleihschrank mit RFID-Fächern für 96 Geräte, der "
            "CHF 28'750.– kostet und an das bestehende Schul-WLAN angebunden wird. Die günstigere "
            "Variante wäre eine reine Online-Reservation ohne Schrank für CHF 3'200.– pro Jahr. "
            "Wir empfehlen den Schrank, weil die Geräte dort auch geladen werden und die Akkus "
            "nach Herstellerangaben 20 % bis 30 % länger halten, wenn sie nicht ständig ganz leer "
            "werden. An einer Partnerschule kann zum Beispiel jede Klasse ihr Gerät in der Pause "
            "selbst holen, ohne dass jemand den Schlüssel suchen muss. Das Risiko ist der "
            "Datenschutz: Das System speichert, wer wann welches Gerät hatte, und braucht "
            "deshalb ein Löschkonzept nach DSG. Die Chance ist, dass die Nutzungsdaten zeigen, "
            "ob wir 2027 mehr oder weniger Geräte brauchen. Die Kosten können um etwa 10 % "
            "steigen, falls der Schrank zusätzliche Stromanschlüsse benötigt."
        ),
        anchors={
            "ask": r"4\.\s?12\.|4\.? dez",
            "recommendation": r"empfehl|wir schlagen|raten zu|beste wahl",
            "risk": r"risik|nachteil|gefahr|datenschutz",
            "opportunity": r"chance|vorteil|nutzungsdaten",
            "example": r"partnerschule|schlüssel|pause",
            "why": r"geladen|akkus|laden",
        },
        lexicon=("Ausleihsystem", "Tablet-Ausleihsystems", "Gerätewagen", "Ausleihschrank",
                 "RFID-Fächern", "Schul-WLAN", "Online-Reservation", "Löschkonzept",
                 "Nutzungsdaten", "Lektionen"),
    ),
)
