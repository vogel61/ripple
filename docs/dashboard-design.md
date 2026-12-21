# Wie die RIPPLE-Seite aussehen soll

**Status:** Entwurf, 15.11.2026. Gehört zu Issue #1 (GitHub `<owner>/ripple`).
Die Vorlage ist [`dashboard-mockup.html`](dashboard-mockup.html) — eine Datei,
kein CDN, kein Framework, kein Build-Schritt, kein `fetch()`. Seit #84 ist sie
**kein handgezeichneter Entwurf mehr, sondern ein erzeugter Schnappschuss der
gebauten Seite**: sechs Tabs untereinander, erzeugt von
`tools/mockup_snapshot.py` aus einer laufenden Instanz, mit dem Commit und dem
Neuerzeugungs-Befehl im Kopf der Datei. Sie wird nach jeder sichtbaren Änderung
neu erzeugt, nicht gepflegt. Der Entwurf ist dieses Dokument.

Dieses Dokument ist die Referenz für den Rebuild (#2). Es beschreibt nicht den
Entwurf als Bild, sondern die Entscheidungen dahinter: welche Farbe was
bedeutet, warum Zahlen rechts stehen, was in jedem Tooltip steht, wo das Layout
bricht. Wer die Seite neu baut, soll gegen diese Sätze prüfen können und nicht
gegen einen Screenshot.

---

## 1. Der Befund

Gemessen an der laufenden Seite: **4 948 px hoch bei 741 px Breite**, eine
Spalte, Spaltenköpfe in 10 px, Speicherbalken als Haarstrich ohne Grenze, fünf
Zustände als Wörter in derselben grauen Schrift, und alle zwei Sekunden ein
Vollreload, der die Scrollposition verwirft.

Die Ursache ist nicht Nachlässigkeit. FA-22 ist eine **Inhaltsliste**, und sie
wurde 1:1 als Tabelle umgesetzt. Die vier Punkte der Liste sind aber vier
verschiedene Arten von Aussage:

| FA-22 | Was es eigentlich ist | Wie es hier aussieht |
|---|---|---|
| 1 Flotte | zwei Vergleichsobjekte, je ein Zustand plus ein Vorrat | zwei Karten mit Speicherbalken |
| 2 Modelle | eine Matrix (Modell × Knoten) mit Resident/Verfügbar | eine echte Tabelle |
| 3 Verteilung | ein Soll-Ist-Vergleich, also Balken | Balken mit Zahlen |
| 4 Entscheidungen | ein Protokoll, chronologisch | scrollendes Feld mit stehendem Kopf |

Eine Tabelle für alle vier ist der Grund für die Höhe: jede Zeile trägt eine
Spalte, die sie nicht braucht, und die Breite bleibt ungenutzt.

**Nummerierung, Stand #19 (neu gezählt mit #56, sechs Tabs seit #71 — fünf seit
#73 plus `Knoten`).** Jede
Überschrift trägt ihre Nummer, keine Lücke — und die Nummern sind die
**Lesereihenfolge innerhalb der Tabs**, nicht die Reihenfolge der FA-22-Liste.
`1 Flotte` (mit den Kennzahlen), `2 Verteilung` (ein Block je Modell,
nebeneinander), `2.1 Last (Knoten, API, Modelle)` (über die volle Breite, direkt
unter `2`), dann `3 Modellmatrix`, `4 Threads`, `5 Letzte Interaktionsrunde`, `6
Betrieb` mit `6.1 Wartung`, `6.2 Modelle`, `6.3 Kalibrierung`, `6.4 Replikation`,
`6.5 Parameter`, `6.6 Neustart`, `7 Knoten` mit `7.1 Per Adresse aufnehmen`,
`7.2 Im Netz suchen`, `7.3 Knoten entfernen`. Damit läuft jeder Tab aufsteigend,
und die Tab-Reihenfolge ist die Zahlenreihenfolge (`1, 2, 2.1 | 3 | 4 | 5 | 6.x |
7.x`). Die
Nummer sitzt in `.idx` mit einem Ring in `--maint`: ein **Kreis** um eine
Top-Level-Nummer, eine **Ellipse** (Pille, Breite folgt dem Text) um eine
Unternummer. Abschnitt 5 heißt seit der Betreiberkorrektur `Letzte
Interaktionsrunde`, nicht mehr `Letzte Entscheidungen`; das Protokoll selbst
bleibt ein Entscheidungsprotokoll.

Weil die Nummern jetzt der Lesereihenfolge folgen, tragen sie die Zuordnung zur
Anforderung nicht mehr selbst. Die steht hier:

| Seite | FA-22-Punkt |
|---|---|
| `1` Flotte + Kennzahlen | 1 Flotte |
| `3` Modellmatrix | 2 Modelle |
| `2` Verteilung | 3 Verteilung |
| `4` Threads | 3 Verteilung (die Registry zeigt den Ist-Anteil, auf den sich die Verteilung bezieht) |
| `5` Letzte Interaktionsrunde | 4 Entscheidungen |
| `2.1` Last (Knoten, API, Modelle) | — (über FA-22 hinaus, #33, #208, #240, #259) |
| `6` Betrieb mit `6.1`…`6.6` | — (über FA-22 hinaus, #10, #11, #13, #16, #25) |
| `7` Knoten mit `7.1`…`7.3` | — (über FA-22 hinaus, #71) |

## 2. Drei Regeln

1. **Die Breite ist ein Werkzeug, kein Zufall.** Bei 1440 px stehen Flotte,
   Modelle und Verteilung nebeneinander. Was untereinander gehört (Protokoll),
   steht untereinander; was verglichen wird (zwei Knoten, zwei Modelle), steht
   nebeneinander.
2. **Zustand ist eine Farbe, kein Wort.** `healthy` / `loading` / `degraded` /
   `maintenance` / `down` müssen aus dem Augenwinkel unterscheidbar sein — und
   zwar auch dann, wenn man die Farben nicht unterscheiden kann. Deshalb trägt
   jeder Zustand zusätzlich eine **Form**.
3. **Eine Zahl ohne Erklärung ist keine Zahl.** Jede Kennzahl auf der Seite hat
   einen Tooltip: ein Satz, was sie ist, und der Endpunkt samt Feld, aus dem sie
   kommt. 593 Tooltips, 56 verschiedene Definitionen.

## 3. Farbe: Zustand, nicht Dekoration

| Zustand | Farbe | Hex | Form | Bedeutung |
|---|---|---|---|---|
| `healthy` | blaugrün | `#57a639` | gefüllter Kreis | antwortet, Identität stimmt |
| `loading` | himmelblau | `#5aa9e6` | halber Kreis mit Ring | lädt ein Modell, nimmt aber Arbeit an |
| `degraded` | orange | `#e8a33d` | gefülltes Dreieck | antwortet, aber über Schwelle oder mit Fehlern |
| `maintenance` | flieder | `#c08bd6` | offenes Quadrat | vom Betreiber aus dem Pool genommen |
| `draining` | weiß | `#e8ecf1` | Tropfen | läuft aus, nimmt keine neue Arbeit an |
| `down` | zinnober | `#e8604a` | Kreuz | antwortet nicht |
| `disabled` | grau | `#7b8694` | hohles Dreieck | vom Betreiber stillgelegt, mit Weg zurück |

**Eine Ausnahme, und nur eine: die Wortmarke.** `RIPPLE` oben links steht in
`#9BBA7D`, einem gedämpften Salbeigrün. Das ist der einzige dekorative Ton der
Seite. Er liegt bewusst neben der Zustandsfarbe `healthy` (`#31c48d`) und nicht
auf ihr: andere Farbe, andere Form (Textur statt Kreis), andere Größe (40 px).
Auf einem Datenelement darf `#9BBA7D` nie erscheinen — dort gilt weiter: Farbe
trägt Zustand, nie Dekoration.

**Warum diese Töne.** Die Palette folgt Okabe-Ito, der Referenzpalette für
Farbfehlsichtigkeit. Reines Grün gegen reines Rot ist genau die Paarung, die
bei Deuteranopie zusammenfällt; Blaugrün gegen Zinnober liegt auch dann noch
auseinander, wenn der Farbton verschwindet, weil sich die Helligkeit
unterscheidet. Der Test ist nicht der Bildschirm, sondern der Ausdruck in
Graustufen — dort bleiben sieben verschiedene **Silhouetten** übrig.

**Warum Formen und nicht nur Farbe.** Ein Kreuz, ein Dreieck und ein offenes
Quadrat sind auch bei 9 px noch unterscheidbar, ein Farbton bei 9 px nicht.
Die Form ist die primäre Information, die Farbe verstärkt sie. Das Wort steht
zusätzlich im Chip, weil ein Dashboard auch vorgelesen und zitiert wird — aber
niemand soll das Wort lesen müssen, um den Zustand zu erkennen.

**Die Legende ist Teil des Entwurfs.** Das Zustandssystem steht einmal
ausgeschrieben unter dem Kopf, mit allen sieben Zuständen und ihren Formen. Es
ist die einzige Stelle, an der ein neuer Leser die Bedeutung lernt; deshalb
steht sie oben und nicht in einem Handbuch. Im Abzug sind beide Knoten
`healthy` — die anderen fünf Zustände sind nur in der Legende zu sehen.

**Sie ist zugeklappt, bis jemand sie öffnet** (seit #181). Der Inhalt bleibt
derselbe, aber die Legende ist über den Knotenkarten der teuerste Platz auf dem
Schirm: sieben Zustände, zwei Zeilen, und wer sie einmal gelesen hat, liest sie
nie wieder — während die Karten bei 1440 × 900 dafür um rund 100 px nach unten
rutschen. Deshalb steht über der Flotte eine Pille `▸ Legende anzeigen`
(`aria-expanded`, `aria-controls="legendBody"`), der Inhalt darunter ist
`hidden`, und die Wahl liegt in `localStorage['ripple_legend_open']` — einmal
geöffnet bleibt sie offen, auch nach einem Neuladen. Im privaten Fenster wirft
der Zugriff eine Ausnahme, die abgefangen wird: dann ist sie zugeklappt, statt
dass die Seite stehen bleibt. Verschieben wäre die Alternative gewesen, tauscht
den Overhead aber nur zwischen „Flotte" und „Verteilung".

**Wo Farbe *nicht* Zustand bedeutet** — das ist die eigentliche Disziplin:

- **Der Speicherbalken ist keine Ampel.** Die Füllung ist eine Menge, kein
  Zustand; sie ist blau, solange die harte Grenze nicht überschritten ist. Erst
  darüber wird sie zinnober, weil sie dann tatsächlich ein Zustand ist. Ein
  Balken, der bei 82 % schon rot leuchtet, erzieht dazu, Rot zu ignorieren.
- **Gründe bleiben grau.** `thread` gegen `ephemeral` ist eine Ursache, kein
  Zustand. Ein Chip in Zustandsfarbe würde das System verwässern.
- **Abweichungen sind bernstein, und nur ab 10 Prozentpunkten.** Darunter ist
  die Abweichung Rauschen und bleibt neutral.
- **In der Verteilung ist Grau das Soll und Blau das Ist.** Der Vergleich ist
  die Aussage; zwei kräftige Farben würden ihn zu einem Wettkampf machen. Das
  Soll ist keine Fläche, sondern eine **Marke**: ein 2 px breiter Strich auf der
  Spur, der auch bei 0 % und 100 % noch sichtbar bleibt. Zwei übereinandergelegte
  Balken hätten den kleineren verdeckt und den Vergleich genau dort zerstört,
  wo er interessant ist.

**Zwei Träger kamen später dazu (#18, #23), und beide bleiben in dieser Regel.**

- **Das Blinken zeigt *wann*, nicht *was* (#18).** Der Punkt neben einem Modell
  sagt „geladen"; solange der Knoten an diesem Modell arbeitet, blinkt er im
  Takt 1 Hz mit einer 500 ms helleren Hälfte **im gleichen Farbton**: orange
  (`--warn`) im Prefill, grün (`--ok`) im Decode, danach wieder stehend. Der
  Gesundheitspunkt des Knotens blinkt grün, sobald **irgend ein** Modell auf ihm
  in PP oder TG ist. Der Grund ist gemessen: ein 26 s Prefill sieht über das Netz
  wie ein leerer Knoten aus, und die Seite hat keine andere Stelle, an der sie
  das zeigen könnte. Die Farbe bekommt dadurch keine neue Bedeutung — orange
  heißt weiter „Achtung", grün weiter „antwortet"; dazu kommt nur der Zeitpunkt.
  Bei `prefers-reduced-motion: reduce` entfällt die Animation, die Phase bleibt
  als **stehende hellere Tinte** (`--warn-bright`/`--ok-bright`) lesbar — sonst
  wäre die Information für genau die Leute weg, die sie am wenigsten schnell
  nachlesen können.
- **Die Ladephase hat Vorrang vor dem Prefill (#149).** Solange ein Knoten die
  Gewichte eines Modells lädt, blinkt der Punkt **blau** (`--load`, 1 Hz,
  hellere Hälfte `--load-bright`) und nicht orange: `pp` ist dort nur ein
  Symptom — die Anfrage wartet, weil die Gewichte fehlen, nicht weil ein
  residentes Modell vorgeladen wird. Die Quelle ist ein eigener Fakt
  (`models[].hosts[].loading`), keiner, den die Seite aus `loaded` und `phase`
  rät; ein 453-GB-Laden dauert Minuten, in denen der Knoten sonst wie ein
  gewöhnlicher Prefill aussähe. Blau ist der Ton der Ladephase, der schon
  `--sum-loading` und der Ledger-Balken tragen — keine neue Bedeutung, dieselbe
  Familie. Bei `prefers-reduced-motion: reduce` steht auch hier die hellere
  Tinte still.
- **Das Schloss ist Bedienerzustand, nicht Störung (#23, #118).** Über dem
  Modellnamen steht ein Vorhängeschloss: offen in `--fg-2`, geschlossen in
  `--down` und der Modellname in `--load`, sobald gesperrt. Offen ist bewusst
  **kein** Erfolgston: ungesperrt heißt ungeschützt, und Grün würde „alles gut"
  behaupten, wo nur nichts entschieden ist. Geschlossen ist die **einzige**
  Stelle, an der `--down` „du hast das gemacht" heißt und nicht „etwas ist
  kaputt" — deshalb trägt der Tooltip das Wort dazu, und deshalb ist das Icon
  ohne Admin-Schlüssel sichtbar, aber wirkungslos. Ein zweites Icon je
  Knotenzeile gibt es nicht: die Sperre gilt dem Modell, nicht dem Knoten, und
  zwei Icons für einen Zustand würden zwei Zustände behaupten. Die Einzelregeln
  stehen unter *Das Schloss in der Modellzeile*.

### Was ein blinkender Punkt verspricht (issue #211)

Ein Punkt sagt etwas über **jetzt**. Er steht für „geladen"; solange er blinkt,
arbeitet der Knoten in diesem Moment an diesem Modell — nicht „hat zuletzt
gearbeitet" und nicht „wird gleich". Deshalb sind `pp` und `tg` getrennt: `pp`
heißt, die Anfrage liegt zwischen Auslieferung und ihrem ersten Token; `tg`
heißt, das erste Token ist da und die restlichen folgen.

**Eine nicht-streamende Anfrage hat kein erstes Token, auf das sie warten
könnte.** Sie liefert ihre Antwort erst am Ende. Ohne #211 blieb sie deshalb ihr
ganzes Leben in `pp`, und eine lange Generierung sah aus wie ein Prefill, der
nicht endet. Seit #211 schaltet sie nach einer **Prefill-Schätzung** auf `tg`:
`prompt_tokens / pp_tps`, wobei `pp_tps` die gemessene kalte Prefill-Rate des
Knotens ist (`hosts[].pp_tps`) oder `placement.rebind.default_pp_tps`; ist
keine von beiden gemessen, gilt eine feste Frist von 30 s. Die Schätzung
behauptet nicht, das erste Token sei da — sie sagt, dass die Prefill-Zeit
vorbei ist, die dieser Knoten für diesen Prompt braucht. Für eine
nicht-streamende Anfrage heißt `tg` also „der geschätzte Prefill ist vorbei",
nicht „erstes Token gesehen".

**Der Ring schreibt nur frische Raten.** Der Fahrtenschreiber
(`hosts[].series`) übernimmt eine Rate nur, wenn sie in den letzten 60 s
gemessen wurde. `tg_tps` ist ein EMA, der einmal je **beendeter** Anfrage
gefüttert wird; während eine Anfrage läuft, steht dort der Wert der vorigen.
Diesen als Live-Probe zu buchen, würde eine Rate in die Kurve schreiben, die in
diesem Moment auf diesem Knoten nicht gemessen wurde — und die Kurve ist der
Preis einer Verschiebung: `rate_h(n)` liest sie als Messung. Ohne frische Rate
trägt die Probe nur `n`, keine Rate. Es ist dieselbe Regel, die schon für
`n = 0` gilt: eine Zahl ohne Messung ist keine Null und kein Punkt, sondern
eine Lücke.

### Der Host-Streifen (issue #89)

Dreißig Threads lesen zu müssen, um zu wissen, welcher auf welchem Knoten
sitzt, kostet Aufmerksamkeit — und die Seite kennt die Antwort längst. Jeder
Block, der zu einem Knoten gehört, trägt deshalb einen **Streifen** an seinem
linken Rand: die Flottenkarte, der Speicherbalken in ihr, der Balken in der
Verteilung und die Thread-Zeile. Ein Blick sagt „dieser Thread sitzt dort", ohne
dass eine Spalte gelesen wird. Der Name bleibt trotzdem im Text: der Streifen
macht das Scannen schneller, er ersetzt die Auskunft nicht.

**Die Farbe leitet sich aus der `node_id` ab, nie aus dem Index.** Ein Knoten,
der den Pool verlässt, würde sonst alle anderen ummalen, und das Gedächtnis des
Betreibers („M3 ist der grüne") wäre nach jedem Neustart falsch. Ohne gemeldete
`node_id` tritt der Name an ihre Stelle — ebenfalls stabil, ebenfalls nicht
positional. Aus 32 Bit FNV-1a über diese Zeichenkette fallen Ton und Muster:

| Platz | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
|---|---|---|---|---|---|---|---|---|
| Ton | 1 | 2 | 3 | 4 | 1 | 2 | 3 | 4 |
| Muster | `solid` | `hatch` | `dots` | `lines` | `hatch` | `dots` | `lines` | `solid` |

| Platz | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
|---|---|---|---|---|---|---|---|---|
| Ton | 1 | 2 | 3 | 4 | 1 | 2 | 3 | 4 |
| Muster | `dots` | `lines` | `solid` | `hatch` | `lines` | `solid` | `hatch` | `dots` |

Kurz: `Ton = Platz % 4`, `Muster = (Platz / 4 + Ton) % 4`. Die **Drehung** ist
der Punkt — zwei Knoten mit demselben Ton bekommen nie dasselbe Muster. Ein
Platz kann doppelt vergeben werden (dann trägt der Name die Auskunft), aber nie
ein Ton ohne ein anderes Muster.

**Die vier Töne, gemessen.** Sie sitzen in der Mitte der vier größten Lücken der
Zustandspalette (36° · 103° · 206° · 282° · 8°) und damit 33–43° von der
nächsten Zustandsfarbe entfernt; keiner liegt auf einem Zustand. Die Helligkeit
ist gestaffelt, damit zwei Töne auch ohne Farbkanal auseinanderfallen:

| Ton | Hex | Farbton/S/V | L* | gegen `--surface` | Wäsche (30 %) | Wäsche gegen `--surface` |
|---|---|---|---|---|---|---|
| `--host-1` | `#56dbc5` | 170°/61 %/86 % | 80 | 10,66:1 | `#26514f` | 2,05:1 |
| `--host-2` | `#9fad58` | 70°/49 %/68 % | 68 | 7,42:1 | `#3c432e` | 1,76:1 |
| `--host-3` | `#bd6c9b` | 325°/43 %/74 % | 56 | 5,00:1 | `#453042` | 1,52:1 |
| `--host-4` | `#6964b0` | 244°/43 %/69 % | 46 | 3,50:1 | `#2c2d48` | 1,36:1 |

Paarweise, Tinte gegen Tinte: 1/2 **1,44:1** · 1/3 2,13:1 · 1/4 3,05:1 ·
2/3 1,49:1 · 2/4 2,12:1 · 3/4 **1,43:1**. Der schwächste Wert ist die Untergrenze
der Zusage: zwei Töne sind auch in Graustufen zwei. Die Wäsche ist der Grund
unter dem Muster, kein Träger einer Aussage — sie liegt bewusst unter 3:1, weil
sie nichts bedeutet; die Tinte darüber trägt.

**Das Muster, nicht nur die Farbe (§6).** Vier Zeichnungen: volle Tinte,
45°-Schraffur (2 px auf 5 px), Punkte (1,2 px auf einem 5-px-Raster),
waagrechte Linien (2 px auf 5 px). Sie liegen als `repeating-linear-gradient`
bzw. `radial-gradient` auf der Wäsche ihres Tons, damit ein gepunkteter Streifen
seinen Ton behält.

**Graustufen, gemessen statt behauptet.** Am laufenden Dienst (`:8011`, zwei
Knoten) mit `html{filter:grayscale(1)}` gerendert und die Streifen pixelweise
ausgezählt (6 px × 160 px, sechsfach vergrößert):

| Knoten | Ton/Muster | Grauwerte im Streifen | Tinte | Zeilenwechsel | Spaltenwechsel |
|---|---|---|---|---|---|
| alpha | 1 / `hatch` | 22 · 72 · 189 | 34,3 % | 0,8 | 2,4 |
| beta | 3 / `lines` | 22 · 54 · 129 | 34,3 % | 4,3 | 1,5 |

Ohne Farbkanal bleiben zwei Merkmale: die **Tinte** liegt 2,07:1 auseinander
(189 gegen 129), und die **Zeichnung** ist gespiegelt — der Schraffurstreifen
wechselt quer zur Spalte (Spaltenwechsel 2,4 gegen Zeilenwechsel 0,8), der
Liniestreifen längs (4,3 gegen 1,5). Beides ist eine Zahl, kein Eindruck.

**Der Streifen ist kein Zustand.** Er ist 6 px breit (3 px in der Verteilungsspur,
4 px in der Thread-Zeile, **gar nicht im Speicherbalken** — siehe unten), liegt
`position:absolute` im **vorhandenen** Innenabstand von 16 px und ist
`aria-hidden` — die Karte wächst um keinen Pixel (gemessen: 668,5 × 405,45 px mit
und ohne Streifen, Flotten-Panel 1361 × 405,45 px, `scrollWidth == clientWidth`).
Die sieben Knotenzustände behalten ihre Formen und ihre Farben; der Streifen
sitzt am Blockrand, nie im Zustandsbereich (Chip, Punkt, Dreieck).

**Wo kein Streifen hingehört (19.11.).** Der Speicherbalken trug eine 4-px-Fassung
des Streifens, damit der Ton auch unter der Füllung sichtbar bleibt. Gemessen
ist das falsch gedacht, in beiden Layouts: bei 756 px Fensterbreite beginnt der
Balken bei x 33, der Kartenstreifen liegt bei 33..39 — der Balken startet
**unter** dem Streifen. Bei 1440 px beginnt er bei 49, der Streifen bei 33..39 —
10 px Abstand, aber **dieselbe Flucht und dasselbe Muster**, und das liest das
Auge als eine durchlaufende Schraffur, die in den Balken blutet. Die Marke lag
also entweder auf dem Streifen, der den Ton ohnehin trägt, oder unmittelbar
daneben in derselben Zeichnung.

Die Regel daraus: **eine Marke muss von ihrem Nachbarn durch Achse oder Abstand
getrennt sein, nicht nur durch das Muster.** Teilen zwei Elemente Ton und Achse,
ist das zweite keine Marke, sondern Rauschen. Der Balken zeichnet deshalb keinen
Streifen (`display:none` mit der Messung im CSS-Kommentar), der Ton kommt vom
Kartenstreifen.

**Grenze.** Sechzehn Plätze für beliebig viele Knoten: ab dem fünften kann ein
Platz doppelt vergeben werden, und zwei Knoten tragen dann dieselbe Farbe *und*
dasselbe Muster. Der Name steht in jeder Zeile, die Auskunft geht also nicht
verloren — die Farbe hört nur auf, für dieses Paar zu helfen.

## 4. Typografie

| Stufe | Größe | Verwendung |
|---|---|---|
| 40 px | Wortmarke | `RIPPLE` in Rubik Microbe, `#9BBA7D`, Sperrung 0.02 em |
| 20 px | Abschnittstitel, Kennzahl | `Flotte`, `Modelle`, der große Wert einer Karte |
| 17 px | Knotenname, Betragszeile | `alpha`, `432,2 GB von 525,4 GB` |
| 14 px | Fließtext | Hinweise, Erklärungen |
| 13 px | Tabellenzelle, Sekundärtext | alle Datenzeilen |
| 12 px | Spaltenkopf, Einheit, Tooltip | `GRÖSSE`, `GB · geschätzt / gemessen` |

**Nichts unter 12 px.** Die 10-px-Spaltenköpfe der alten Seite waren kein
Stilmittel, sondern ein Defekt: bei 10 px ist ein Versalwort mit Sperrung
gerade noch ein Muster, kein Wort mehr. 12 px ist die Untergrenze, auch für
Einheiten und Tooltips.

**Einheiten stehen im Kopf, nicht in der Zelle.** `Größe` mit der Unterzeile
`GB · gesch. / gem.`, darunter `453,6 / 432,0`. Die Zelle enthält nur Ziffern;
die Einheit steht einmal, nicht dreißigmal. Das ist der Unterschied zwischen
einer Spalte, die man überfliegt, und einer, die man liest.

**Eine Kopfzelle je Datenspalte — und keine Unterzeile breiter als ihre
Spalte.** Das Kopfband der Modelltabelle ist acht Zellen breit, weil der
Datenkörper acht Spalten hat; die Zählung ist maschinell geprüft
(`thead th` == `tbody tr td`), nicht nach Augenmaß. Jede Unterzeile nennt die
Einheit *ihrer* Spalte und bricht innerhalb der Spalte um, statt unter die
Nachbarspalte zu laufen: `geladen` trägt `ja/nein` (ein Zustand, keine Größe),
`Größe` trägt `GB · gesch. / gem.`, `Kontext` trägt `Token`, `tok/s` trägt
`measured here` (§5: die Zelle zeigt die Messung dieses Modells auf diesem
Knoten, die Kapazität der Maschine steht im Tooltip). Vorher trug `geladen` gar
keine Unterzeile und die breite Größen-Unterzeile lief nach links unter die
Nachbarspalte — zwei Beschriftungen
fast ohne Abstand, und der Leser ordnete die Einheit der falschen Spalte zu.
Eine Haarlinie zwischen den Kopfzellen trennt sie zusätzlich, ohne den
Datenkörper zu zerschneiden.

**In der Verteilung hat jede Zahl ihre eigene Spalte.** `Ziel %`, `Ist %` und
`Abweichung` (Prozentpunkte) stehen als drei beschriftete Spalten nebeneinander,
mit einem Kopfband über dem Block. Vorher stand die Abweichung als Chip
zwischen den Wörtern „Ziel" und „Ist" und las sich dadurch wie der Zielwert.
Zwei Zahlen mit einer Beschriftung sind keine Aussage, sondern eine Falle.

**Drei Spalten sind eine Aussage, drei sind ihr Kontext (#277).** `Ziel`,
`Ist` und `Abweichung` beantworten zusammen eine Frage — verteilt die Flotte,
wie sie konfiguriert ist? — und stehen deshalb in einem gemeinsamen Band mit
einem Klammerstrich über genau diesen drei Spalten. `tok/s`, `je Anfrage` und
`Anfragen` beschreiben die Bedingungen, unter denen der Vergleich gilt, und
treten zurück: der Kopf von 600 auf 500 und in `--fg-3`, der Wert in `--fg-3`.
Vorher standen alle acht Köpfe in 600 und `--fg-2`, und `Anfragen` und `Ist`
waren beide `--fg` — *„the presentation is confusing because `requests` and
`actual` are both bold and obviously have nothing to do with each other"*
(Betreiber, 13.12.2026). 96 : 19 Anfragen gegen 75 : 25 Slots sind drei Größen
auf drei Horizonten; sie dürfen nicht wie eine Rechnung aussehen. `Ziel` ist
seitdem nicht mehr der einzige gedimmte Wert: der Vergleich spricht in einer
Stimme.

**Ein Kopf bricht um, eine Spalte wird für ein Wort nicht breiter (#276).** Die
Kopfzelle der Verteilung ist 52–58 px breit, und ein längeres Wort
(`Požadavky`, `Csomópont`, `maintenant`) lief mit `nowrap` in die Nachbarspalte
— gemessen bei 1440 px in fünfzehn von sechzehn Sprachen; deshalb bricht die
Zelle um (`white-space:normal`, `overflow-wrap:anywhere`, `hyphens:auto`, das
Dokument trägt `lang`), und die zusätzlichen Zeilen kostet der Block, nicht der
Balken.

**Unter 820 px ersetzen zwei Zahlen eine Zeile, kein Tooltip (#237, #238).** Acht
Spuren passen in 400 px nicht — die Modellspalte fiele auf null. Die zwei
Rate-Spalten sind dort `display:none`, und jede Modellzeile trägt die beiden Zahlen
in einer eigenen Zeile unter dem Knotennamen (`gesamt 92,5 tok/s · je Anfrage 30,8`),
mit den Beschriftungen der Spalten, die sie ersetzen. Der Tooltip der Zeile trägt sie
weiterhin, aber er ist auf einem Telefon keine Auskunft: gemessen am 8.12.2026 waren
alle 24 Raten-Zellen unsichtbar, und der Zeilen-Tip nur über eine Stelle erreichbar,
die keinen eigenen Tip hat — die versteckten Zellen lassen sich gar nicht treffen.
Eine Zahl hinter einer unauffindbaren Geste ist eine verborgene Zahl.

**Der Ist-Anteil gehört dem Modell, das Ziel dem Knoten (#238).** Die drei
Spalten stehen in einem Block, der mit einem Modellnamen überschrieben ist,
also messen sie dieses Modell: `Ist %` ist der Anteil **seiner** Slots an seinen
eigenen, aus `threads.model_share` — roh gezählt, wie die Zeile `N von M Slots`
zwei Zeilen darüber. Der abklingende Zähler (`weighted_slots`) bleibt beim
Balancer: er entscheidet, wohin *neue* Arbeit geht, und ein Gespräch, das fünf
Minuten still war, ist deshalb noch lange nicht von seinem Knoten verschwunden.
Die erste Fassung dieses Schlüssels rechnete mit dem Decay und zeigte in einer
Zeile `1 von 40 Slots` neben `Ist 0,0 %` (gemessen 8.12.2026). `Ziel %` dagegen ist `host.weight / total_weight`: es
gibt **kein** Modell-Ziel, weder in `config.yaml` noch in `models.yaml`, und die
Spaltenunterschrift sagt das (`node weight`). Gemessen am 8.12.2026 stand hier
vorher `threads.actual_share`, der Anteil **aller** gebundenen Slots am Knoten:
DeepSeek hatte 46 Anfragen auf M5 und keine auf M3, hielt je einen Slot — und
der Block las `50,0 / 50,0`, weil die Flotte zufällig 20:20 stand.

**Die Zielspalte spricht den Schlüssel des Modells — seit #287 nur den
Decode-Schlüssel.** `Ziel %` war der Gewichtsquotient — für ein
Embedding-Modell die falsche Frage: es ist reine Prefill-Arbeit, und die läuft
auf diesen zwei Maschinen 3,92 : 1 statt 1,5 : 1. Gemessen am 13.12.2026
standen 17 : 83 im Fenster und −23 Prozentpunkte in der Spalte, obwohl der
Knoten in *seiner* Währung im Ziel lag. RIPPLE rechnet deshalb zwei Schlüssel
neben dem Gewicht — Prefill (`pp_tps`) und Decode (`tg_tps`) —, die Platzierung
wählt nach Anfrageklasse, und der Block liest
`models[].hosts[].target_share` (die Zahl, gegen die dieses Modell wirklich
platziert wird). Die Unterschrift nennt den Schlüssel (`Decode-Anteil`); ohne
gemessene Rate bleibt `Knoten-Gewicht` stehen, denn dann *ist* die Zahl der
Quotient der Gewichte.

**Die Prefill-Spalte ist am 14.12.2026 wieder ausgezogen (#287).** Sie war auf
beiden Knoten dauerhaft leer, und das war kein Fehler des Schätzers: einen
Prefill-Anteil gibt es nicht. Ein Prefill wird gegen keine Quote platziert, und
`hosts[].target_share_pp` entsteht nur, wenn jemand `hosts[].pp_tps` von Hand
setzt — der Schätzer schreibt seine Raten bewusst je (Knoten, Modell)
(`load_keys.<host>.models.<model>.pp_tps`), weil die Rate dem Modell auf dieser
Maschine gehört und nicht der Maschine. Eine Spalte, die immer `—` zeigt, ist
keine Spalte, sondern eine Behauptung über eine Größe, die es nicht gibt. Ein
Prefill-Modell steht deshalb wieder auf dem Gewichtsquotienten
(`Knoten-Gewicht`), und die per-Modell-Prefill-Raten stehen im Modell-Tab, wo
die Raten sind — nicht als Ersatzgröße in diesem Block. Der Flottenblock bleibt
beim Gewicht: er zählt Slots. Formel und Schreibweg: `docs/load-keys.md`.

**Die Flotte steht einmal darüber — als Block, nicht als Satz.** Was
`threads.actual_share` sagt — wie die Slots über die Maschinen verteilt sind,
über alle Modelle — ist eine Aussage über die Knoten. Sie steht als eigener
Block über den Modellblöcken und wird nicht achtmal wiederholt; in einem Block
mit einem Modellnamen las sie sich wie die Verteilung dieses Modells.

Die erste Fassung war eine Zeile (`Flotte: 3 von 40 Slots · Ist 66,7 % / 33,3 %
· Ziel 60,0 % / 40,0 %`), und der Betreiber hat sie am 8.12.2026 zurückgewiesen:
*„welcher Wert gehört zu welcher node? Stell dir vor, es gibt 5 nodes, wer soll
sich da noch auskennen? Das Verteilungsziel kann doch unmöglich auf Slots
basieren, so sieht es aber aus."* Beides war richtig — zwei Prozentpaare in
fester Reihenfolge ohne einen Knotennamen, und die Slot-Zahl davor ließ den
Gewichtsquotienten wie eine Slot-Rechnung aussehen. Der Block trägt jetzt
dasselbe Raster wie ein Modellblock: eine Zeile je Knoten, jede Zahl unter ihrer
Beschriftung, in derselben Schriftgröße. Das Ziel steht als eigene Spalte da
(`Knoten-Gewicht`), die Slots als Zähler im Kopf des Blocks, wo sie hingehören —
als Zustand, nicht als Rechnung.

**Die zwei Rate-Spalten der Flottenzeile zählen den Knoten (#278, 13.12.2026).**
Sie standen bis dahin als fester Strich (`—`) da, mit dem Satz „die Flotte hat
keine Rate, den Durchsatz je Knoten trägt die Flottenkarte" — richtig für die
Währung des *Modells* (eine Zeile trägt mehrere Modelle, also gibt es keine Rate
des Modells), falsch für die Zeile: das Ledger zählt je **Knoten**, und beide
Zahlen existieren dort. `tok/s` ist `completion_tokens / sampled_seconds`, also
was der Knoten je Wanduhrsekunde geliefert hat, alle Modelle zusammen; `÷ n` ist
`completion_tokens / generation_seconds`, die Rate **eines** Streams, während er
generiert. Der Quotient der beiden ist die zeitlich gemittelte Zahl der
generierenden Streams — genau das `n`, durch das `÷ n` im Modellblock teilt, also
sprechen beide Blöcke eine Sprache; der gemeinsame Tooltip beider Zellen nennt
die zwei Nenner (`sampled_seconds` gegen `generation_seconds`), damit die
Spalten nicht als dieselbe Größe gelesen werden. Die Quelle ist das **Ledger**
(`load.hosts[]`) und nicht die 5-s-Serie: die Serie läuft je Modell und würde in
einer Zeile, die alle Modelle trägt, Modelle mischen — das Ledger ist bereits je
Knoten summiert. Gemessen am 13.12.2026 (Fenster 10 592 s): alpha 505 RQ,
266 509 CTK, 5 219,65 gen-s → `26,7` und `51,1`; beta 175 RQ, 125 436 CTK,
2 988,05 gen-s → `12,6` und `42,0`. Ohne gezählte Nutzung bleibt `—` stehen —
deckt `requests_without_usage` alle Anfragen des Knotens oder sind
`sampled_seconds`/`generation_seconds` null, dann wäre `0 / 7140 s` eine Messung
von null statt keiner —, und der Tooltip sagt, warum. Unter 820 px tragen auch
die Flottenzeilen die zwei Zahlen in ihrer eigenen Zeile, wie die Modellzeilen.

**Der Block hebt sich durch Fläche und Schrift ab, nicht durch eine Farbe
(08.12.2026).** Er ist eine Ebene über den Modellen — eine Stufe heller
(`--surface-2` statt `--surface`) und der Name als Überschrift (14 px, 600)
statt als Zeilenbeschriftung (13 px, 400), dazu eine hellere Haarlinie
(`--line-2`) unter dem Block. Zwei Träger für dieselbe Aussage, und keiner
davon ist eine Bedeutung, die schon vergeben ist. Der Betreiber hatte einen
Rahmen in der Maintenance-Farbe vorgeschlagen; das ist abgelehnt: violett
(`--maint`) heißt in diesem Dashboard „Knoten ist aus dem Pool genommen"
(Banner, Knotenzustand) und ist zugleich das `Gemischt`-Segment der Lastbalken.
Ein violetter Rahmen um die Flotte würde „die Flotte ist in Wartung" behaupten
— das Gegenteil dessen, was der Block zeigt. Eine hellere Fläche sagt nur „eine
Ebene über den Modellen", und das ist wahr.

Was der Block *ist*: die Bilanz der Flotte gegen die Gewichte. Was er nicht ist:
der einzige ehrliche Block. Die Modellblöcke darunter sind genauso gemessen —
und die Zahl, an der die Platzierung tatsächlich rechnet, ist `model_share` je
Modell und Knoten, nicht `actual_share`. Der Flottenblock beantwortet „ist die
Flotte im Gleichgewicht?", die Modellblöcke beantworten „stimmt es für dieses
Modell?". Beides gehört auf die Seite; nur die Frage ist eine andere.

**Ohne belegten Slot gibt es keinen Ist-Anteil.** Ein Block mit `0 von 40 Slots`
zeigt keine 100 % und keine 0 %, sondern den Satz „keine Slots belegt — kein
Ist-Anteil". 0 geteilt durch 0 ist keine Messung; die Prozentwerte wären eine
Division durch null, die wie ein Befund aussieht. Die Zeilen bleiben dabei
stehen: in der Spalte des Balkens steht dann `kein warmer Thread` — der Grund,
nicht die Folge.

**Zwei Währungen, zwei Spalten (#91).** Der Slot-Anteil ist die Routing-Größe,
aber er zählt **Threads**, nicht Arbeit. Ein Modell, das auf beiden Knoten
geladen ist und Anfragen bedient, ohne einen warmen Thread zu halten, hatte
hier gar keine Zeile — es sah abwesend aus, obwohl es arbeitete (gemessen:
`Qwen3.5-9B-oQ4e-mtp`, 127 Requests im Log, null Threads). Deshalb heißt die
Spalte jetzt **`Thread-Anteil`** und nicht mehr `Anteil`: sie sagt, was sie
misst. Daneben steht die zweite, ehrliche Zahl — **Requests je (Knoten, Modell)
im Fenster**, dasselbe Fenster wie der Verlauf (900 s). Ein Modell erscheint,
sobald es einen Slot hält **oder** im Fenster Requests bedient hat; ein Modell
ohne beides bekommt weiterhin keine leere Zeile. Damit ist „verschwunden" von
„gerade kein warmer Thread" unterscheidbar, ohne dass die Routing-Größe
verschwindet.

**Eine dritte Währung (#202).** Ein Embedding- oder Rerank-Modell hält nie einen
Slot; seine Arbeit ist deshalb nur über die Requests zu sehen — und fünfzig
Reranks über je ein Dokument wiegen dort so viel wie fünf über je fünfzig. Der
**Arbeitsanteil** misst stattdessen die Token, die die Knoten selbst für dieses
Modell im selben Fenster gemeldet haben (`hosts[].work_by_model`). Er steht
hinter `dashboard.utility_share: work` und ist standardmäßig aus; ohne
Arbeitsdaten im Fenster fällt der Block auf den Anfrageanteil zurück und sagt
es.

**Zahlen rechts, Text links.** Mit `font-variant-numeric: tabular-nums` haben
alle Ziffern dieselbe Breite; rechtsbündig stehen deshalb die
Dezimaltrennzeichen und die Größenordnungen untereinander. `0` und `524 288`
beginnen an derselben Kante zu enden — das Auge vergleicht eine Spalte an ihrem
rechten Rand, nicht an ihrem linken. Linksbündige Zahlen zwingen es, für jede
Zeile den Anfang zu suchen; genau das war auf der alten Seite der Fall.
Auch die Uhrzeit steht rechts, damit die Doppelpunkte auf einer Linie liegen.

**Zwei Zeilen pro Spaltenkopf.** Oben das Wort in Versalien mit Sperrung
(0.075 em), darunter die Einheit oder die Qualifizierung in normaler Schrift
und gedämpfter Farbe. Damit trägt der Kopf die Information, die sonst in jeder
Zelle stünde.

### Die Wortmarke

`RIPPLE` steht in **Rubik Microbe** (Google Fonts, SIL Open Font License 1.1),
40 px, Großbuchstaben, `#9BBA7D`. Die Schrift ist eine Textur: die Buchstaben
bestehen aus Zellen statt aus Flächen, was zum Namen passt und dem Kopf der
Seite etwas gibt, das keine Tabellenzahl leisten kann.

Eingebettet wird sie **lokal, nicht über Google Fonts**: die Seite lädt nichts
aus dem Netz (FA-22), also liegt die Datei im Repo — `ripple/static/fonts/`
in der echten Seite, im Mockup als Base64-Daten-URI in derselben HTML-Datei.
Ausgeliefert wird ein Subset auf die fünf Buchstaben des Wortes (R, I, P, L, E,
8,8 kB woff2 statt 235 kB); ein anderes Wort in dieser Schrift braucht ein neues
Subset. Die Lizenz liegt als `OFL.txt` neben der Datei und muss mitgeliefert
werden — Rubik Microbe ist unter OFL 1.1 frei, auch kommerziell.

Cap-Höhe 700/1000 em: bei 40 px sind die Versalien 28 px hoch. Das ist die
Größe, in der die Textur lesbar bleibt; unter 28 px zerfällt sie in Punkte.

## 5. Der Speicherbalken

Der Balken beantwortet genau eine Frage: **wie viel Platz ist noch, bevor der
Guard „nein“ sagt.** Deshalb ist er von links nach rechts gebaut:

1. **Spur = Decke.** Die volle Breite ist `ceiling_bytes`. Der Balken endet
   also dort, wo der Knoten nicht mehr darf, nicht irgendwo im Freien.
2. **Füllung = belegt, und zwar gemessen.** 14 px hoch, mit Innenkante, nicht
   6 px als Haarstrich. Ein Vorrat, den man als Linie zeichnet, sieht aus wie
   ein Trennstrich. Die Füllung ist die Summe der `actual_size` der residenten
   Modelle — der Wert nach dem Laden, nicht die laufende Schätzung des Knotens
   (`engine_pool.current_model_memory`), die daneben schraffiert steht.
3. **Der Schätzungsüberschuss ist schraffiert.** Zwischen der Messung und
   `used_bytes` liegt die Strecke, die nur die Schätzung behauptet (M5 21,4 GB,
   M3 18,1 GB). Sie steht als zweites, heller schraffiertes Stück in derselben
   Spur: die Schätzung bleibt sichtbar, ohne sich als Messung auszugeben. Ist
   die Schätzung kleiner als die Messung, entfällt das Stück — die Messung
   bleibt die Füllung.
4. **Die Decke ist gezeichnet.** Eine 2 px breite Kante am rechten Ende, die
   über den Balken hinausragt. Ohne diese Kante ist „voll“ eine Behauptung.
5. **Die harte Grenze ist gestrichelt und schraffiert.** Ab `hard_threshold`
   (95 %) liegt ein schraffiertes Feld; dort verweigert der Guard das Laden
   (HTTP 507). Man sieht also gleichzeitig, wie voll es ist und wo die Wand
   steht. Die Linie sitzt bei `0.95 × ceiling_bytes`, also basisunabhängig —
   **entschieden wird dort aber auf der Schätzung** — der residenten Schätzung,
   wenn der Knoten eine veröffentlicht (`resident_size`, #320), sonst der vollen
   `estimated_size`. Darum steht an der Zahl `Grenze 95 % (geschätzt)`, und die
   Farbe des Balkens folgt der Schätzung, nicht der Messung.
6. **Die Zahl steht darüber, die Reserve darunter.** `432,2 GB von 525,4 GB`
   (gemessen), darunter klein `geschätzt 453,6 GB`; in der Fußzeile
   `82,3 % belegt · 93,1 GB Reserve · Grenze 95 % (geschätzt)`. Belegung und
   Reserve sind auf der Messung gerechnet. Die Schätzung steht als eigener Satz
   daneben, nicht in derselben Rechnung.

Die Farbe wechselt erst, wenn die harte Grenze überschritten ist (§3). Bis
dahin ist der Balken eine Mengenangabe.

### Datenvertrag für #2: zwei Basen, nie gemischt

RIPPLE muss in `/healthz` je Knoten `used_bytes_measured` liefern — die Summe
von `models[].hosts[].actual_size` aus oMLX `/v1/models/status`. `used_bytes`
behält seine bisherige Bedeutung: `engine_pool.current_model_memory` aus oMLX
`/health`, also die Summe der **geschätzten** Größen. Beide Felder sind Pflicht,
weil sie zwei verschiedene Fragen beantworten.

**Platzierung, Eviction und der Guard rechnen mit der Schätzung — der residenten
Schätzung (`resident_size`), wenn der Knoten eine veröffentlicht** (#320): das
ist der Wert, mit dem oMLX selbst kalkuliert. Eine Anzeige auf gemessener Basis
darf diese Entscheidung nicht umdeuten, und die beiden Basen werden nie in einer
Rechnung gemischt: Anzeige, Belegung und Reserve auf der Messung, Guard und
Schwelle auf der Schätzung. Fehlt `used_bytes_measured`, fällt die Karte auf
`used_bytes` zurück (`h.used_bytes_measured ?? h.used_bytes`) und zeigt dann
Schätzwerte — sichtbar schlechter, aber nie leer.

**Woher der Wert kommt.** Gebildet wird er in `ripple/hosts.py`
(`HostRuntime.used_bytes_measured()`), ausgeliefert von `HostRuntime.to_dict()`
und damit Teil jedes `hosts[]`-Eintrags in `/healthz`. Drei Fälle, die den Wert
sonst stillschweigend verfälschen würden:

- Ein Modell ohne `actual_size` wird **übersprungen**, nicht als 0 gezählt:
  „keine Angabe“ ist nicht dasselbe wie „null Byte“.
- Eine gemeldete **0 zählt als Beitrag**: ein residentes Modell, das keinen
  Speicher belegt (ein reiner Tokenizer-Eintrag), darf die Summe nicht
  „unbekannt“ machen.
- Gibt **kein** residentes Modell eine Größe an, ist das Feld `null` — „nicht
  gemessen“, nicht „leer“. Genau dafür existiert der Rückfall oben.

`tests/test_dashboard.py` hält beides fest: die Summe über zwei geladene Modelle
und die Regel, dass `None` und `0` sie nicht vergiften.

### Eine tok/s-Zahl, und sie gehört dem Modell (#30, neu entschieden in #124)

Dieselbe Regel gilt für die Rate, und sie stand lange falsch: die Spalte `tok/s`
hieß `gemessen` und zeigte `models[].hosts[].tg_tps`. Dieser Wert ist aber keine
Eigenschaft der Maschine. oMLX meldet `generation_tokens_per_second` **je
Anfrage**, und `HostRuntime.record_rate` glättet die Folge mit alpha 0,3. Die
Zahl fällt also, sobald mehrere Anfragen parallel laufen — sie beschreibt den
Moment, nicht den Knoten. Der Backend-Code weiß das längst: `ripple/placement.py`
rechnet mit `cfg.tg_tps` und sagt das im Kommentar dazu.

Die Antwort von #30 war, **zwei** Basen in eine Zelle zu stellen: links die
Live-Rate, rechts die kalibrierte Kapazität aus `config.yaml`, getrennt durch
denselben Schrägstrich wie `inflight 3 / 6`. Das war falsch, und der Betreiber
hat es am 20.11.2026 an der M5 gesehen: die Spalte zeigte einen Wert für Modelle,
die auf diesem Knoten **nie geladen** waren — und für `MarkItDown`, das als
virtuelles Builtin über die API überhaupt nicht nutzbar ist. Die Kapazität ist
eine Messung der **Maschine** aus einem AS-6-Lauf, keine Eigenschaft eines
Modells; als rechte Hälfte einer Modellspalte sah sie aus wie eine Messung
dieses Modells. Eine Rate, die für dieses Modell auf diesem Knoten nie gemessen
wurde, ist keine Tatsache über das Modell — sie ist die Zahl eines anderen.

Deshalb zeigt die Spalte seit #124 **eine** Zahl:

| Zelle | Was sie ist | Quelle |
|---|---|---|
| **der Wert** | die für dieses (Knoten, Modell)-Paar gemessene Dekodierrate, vom Dienst exponentiell geglättet — sie fällt mit der Parallelität | `/healthz → models[].hosts[].tg_tps` |
| **`—`** | es gibt für dieses Paar noch keine Messung | derselbe Pfad, `null` |
| **Tooltip** | was die Zahl bedeutet, seit wann sie gilt, und — ausdrücklich als Eigenschaft der Maschine benannt — die kalibrierte Kapazität aus `config.yaml`, mit der `placement.py` rechnet | `/healthz → models[].hosts[].tg_tps`, `/config → hosts[].tg_tps` |

Drei Regeln, die daraus folgen:

- **Der Strich ist die Abwesenheit einer Messung, die 0 ist eine Messung.** Beide
  sehen in der Zelle verschieden aus (`—` gegen `0,0`), und der Tooltip sagt es
  zusätzlich in Worten. Vorher war der Unterschied nicht darstellbar, weil neben
  dem Strich immer eine Zahl stand.
- **Keine Persistenz.** Die Spalte heißt „seit dem Start dieses Prozesses
  gemessen“; das steht im Tooltip. Der Kalibrier-Store ist nach
  `identity_seen` (`owner_hash` aus `/admin/api/device-info`, mit dem
  konfigurierten Host als Rückfall; issue #284) geschlüsselt und beschreibt die
  Maschine — eine per-Modell-EMA dort abzulegen
  würde genau die zwei Basen mischen, vor denen §5 warnt. Nach einem Neustart
  ist die Spalte leer, bis der erste Request sie füllt; das ist die ehrliche
  Anzeige, nicht ein Verlust.
- **Ein Builtin bekommt nie eine Rate.** `MarkItDown` ist `models[].builtin`
  (seit #118) und `dispatch: false` auf jedem Knoten: es wird nie geroutet, also
  nie gemessen, also steht dort dauerhaft `—`. Der Tooltip sagt warum
  (`lock.builtin_tip`).

Die Unterzeile der Spalte heißt entsprechend nicht mehr `live / capability`,
sondern `measured here` (`hier gemessen`) in allen sechzehn Katalogen. Die
Kapazität der Maschine bleibt sichtbar — im Tooltip, nicht in der Zelle, und nie
in einem Satz, der sie als Rate eines Modells ausgibt.

## 6. Layout und Umbruch

Seit #56 ist die Seite in Tabs geteilt, seit #73 sind es **fünf**, seit #71 mit
`Knoten` **sechs**; der Aufriss unten ist der Tab `Flotte`. Er hat seit #73
**keine zwei Spalten mehr**: die Thread-Registry ist ausgezogen, und was bleibt,
ist eine Spalte — `2` legt seine Modellblöcke selbst nebeneinander.

```
1440 px                         900 px (eine Spalte)
┌─────────────────────┐         ┌────────────────────┐
│ alpha    │ beta    │         │ alpha              │
├─────────────────────┤         ├────────────────────┤
│ Kennzahlen (7)      │         │ beta               │
├──────────┬──────────┤         ├────────────────────┤
│ DeepSeek │ Qwen     │  ← 2    │ Kennzahlen (2×2)   │
├──────────┴──────────┤         ├────────────────────┤
│ Auslastung (2.1)    │         │ DeepSeek (2)       │
└─────────────────────┘         ├────────────────────┤
                                │ Qwen (2)           │
                                ├────────────────────┤
                                │ Auslastung (2.1)   │
                                └────────────────────┘
```

`2` ist **ein Block je Modell** — der Modellname ist die Überschrift des
Blocks, die Blöcke stehen nebeneinander und unter 900 px untereinander. `2.1`
folgt direkt darunter und nimmt die volle Breite: die Lücke, die das alte
Zweispalten-Raster unter der kürzeren Spalte ließ („Zahnlücke"), gibt es nicht
mehr, weil es kein Raster mehr gibt, in dem zwei Blöcke um dieselbe Zeile
konkurrieren.

| Breite | Was passiert |
|---|---|
| ≥ 1180 px | Flotte zweispaltig, Kennzahlen siebenmal, Verteilung ein Block je Modell nebeneinander (~680 px je Block), 2.1 über die volle Breite |
| < 1180 px | Kennzahlen vier Spalten |
| < 1100 px | Flotte eine Karte je Zeile, Legende vierspaltig, **Thread-Liste eine Spalte** (seit #143; vorher 1200 px) |
| < 900 px | Verteilung untereinander (ein Block je Modell in einer Spalte), Kennzahlen zwei Spalten, Kartenkennzahlen 2 × 2, Kopf untereinander, Legende zweispaltig |
| < 820 px | Tabellenschrift 12 px, Modellname bricht um statt abgeschnitten zu werden, Verteilungsbalken schmaler, Verlauf scrollt waagerecht |
| < 700 px | 6.5 und der Verlauf werden **Blöcke**: eine Zeile je Eintrag, ein Wert je Zeile, der Bezeichner steht am Wert (`data-label`) |

**Die Thread-Liste wird bei 1100 px einspaltig, nicht bei 1200 (issue #143).**
Bei 1100 px sind die zwei Spalten 518 px breit und der Schlüssel behält 205 px —
gemessen, nichts kürzt, keine Zeile läuft über; bei 1060 px kürzen drei von vier
Schlüsseln. Die alte Grenze 1200 lag über dem, was ein iPad 10,9"/11" im
Querformat meldet (1180–1194 CSS px): es bekam eine Spalte, obwohl zwei getragen
hätten.

### Unter 700 px: Blöcke statt Spalten (issue #134)

Eine Tabelle mit `table-layout:fixed` ist genau so breit wie ihr `colgroup`.
Ist das Panel schmaler als die Summe der festen Spalten, bekommt die eine
`auto`-Spalte den negativen Rest — und der wird auf **0** geklemmt. Gemessen an
einer Live-Instanz (CDP, CSS-Stand `2cb1545`):

```
6.5 Parameter, Viewport 492 px, Tabelle 476 px
  Spalten 72 / 168 / 0 / 108 / 128 px, Wertspalte 0 px, scrollWidth 20 px
Verlauf, Viewport 390 px, Panel 356 px
  Tabelle 622 px im 356-px-Kasten, Spalten 78 / 0 / 104 / 92 / 84 / 62 / 112 / 90
  Modell 0 px (braucht 56), Thread 104 px — die Kopfzeilen lagen übereinander
```

Der Inhalt lief in einem 0-px-Kasten über, und `overflow-wrap:break-word` brach
mitten im Token (`0.0.0` / `.0:80` / `10`) — ein Umbruch, der wie ein Tippfehler
aussieht. Eine Tabelle, deren halbe Information in einer abgeschnittenen
Kopfzelle hängt, ist für niemanden lesbar; sie ist keine Tabelle mehr, sondern
ein Stapel übereinanderliegender Spalten.

Unter **700 px** ist deshalb eine Zeile ein **Block** und ein Wert eine Zeile.
Die Umsetzung ist eine Media-Query und kein zweites Markup — dieselben Zellen,
andere Anzeige:

- `table`, `thead`, `tbody`, `tr`, `td` auf `display:block`, `thead` fort,
  `colgroup` fort. Damit gibt es keine Spalten mehr, die um dieselbe Zeile
  konkurrieren; die Breite eines Wertes ist die Breite des Panels.
- **6.5**: Zeile 1 `[Streifen] Bereich · Parameter` (der Knoten-Streifen aus
  #131 bleibt, wo er war — in der Scope-Zelle), Zeile 2 der Wert in Mono über
  die volle Breite (`overflow-wrap:anywhere` als letzte Zusage), der
  „Neustart nötig“-Hinweis auf eigener Zeile darunter, Zeile 3 Herkunft und
  Zurücksetzen als kleine Chips.
- **Verlauf**: Zeile 1 Zeit + Thread-Schlüssel (der Schlüssel in Mono, bricht
  erst, wenn er nicht mehr passt), darunter je ein beschriftetes Paar —
  `Modell`, `Knoten`, `Grund`, `Prompt`, `Dauer`, `Status`. Kein Wert hängt
  mehr an einer Spaltenüberschrift, die es im Block nicht gibt.

`display:block` nimmt der Tabelle die Semantik für Screenreader: eine Zelle ist
dort kein „Wert in Spalte X“ mehr. Das ist bewusst hingenommen, **weil** jeder
Wert ein explizites Label behält — `data-label` an jeder Zelle, gefüllt mit
demselben Wort wie der Spaltenkopf aus demselben Katalog (keine neuen Ids), im
Block sichtbar vor dem Wert. Die Alternative wäre eine Tabelle, die für alle
unlesbar ist; ein Label, das niemand sieht, ist die schlechtere Hälfte davon.

Ab **1440 px ändert sich nichts**: alle Regeln stehen hinter der 700-px-Grenze.
Gemessen an einer Wegwerf-Instanz (Port 8097, 21.11.2026):

| Breite | 6.5 | Verlauf |
|---|---|---|
| 1440 px | 96 / 280 / 703 / 150 / 132 px | 104 / 580 / 168 / 100 / 116 / 84 / 126 / 96 px |
| 390 px | Wert 358 px (alle 40 Zeilen), `0.0.0.0:8097` in **einem** Rect | Zeit 80 + Thread 246 = 336 px in Zeile 1, jede weitere Zelle 336 px |

Bei 390 px ist `document.documentElement.scrollWidth == innerWidth` (390) in
beiden Tabs, und kein Token ist zeichenweise gebrochen. Die Zeit-Zelle ist die
einzige, die schmaler als 300 px bleibt (80 px): sie teilt sich Zeile 1 mit dem
Thread-Schlüssel, zusammen 336 px — zwei Zellen à 300 px passen in 336 px nicht,
und die Alternative wäre, die Zeit in eine eigene Zeile zu stellen.

### Tabs (issue #56, fünf seit #73, sechs seit #71 mit `Knoten`)

Die Seite war bei 1440 × 1000 **2 785 px** hoch — 2,8 Bildschirme für ein
Fenster, das immer nur eine Frage beantwortet. Die Blöcke stehen deshalb in
Tabs; die Leiste (`nav.tabs`, `role="tablist"`) klebt am Seitenkopf. Seit #73
sind es fünf, seit #71 mit `Knoten` sechs: die Thread-Registry wächst mit der
Zahl der Gespräche und hat den Flotten-Tab auseinandergezogen; `Knoten` wurde
angehängt, damit die Lesereihenfolge unverändert bleibt.

| Tab | Blöcke | Höhe bei 1440 × 1000 |
|---|---|---|
| `Flotte` | Legende, Banner, 1 Flotte + Kennzahlen, 2 Verteilung (ein Block je Modell), 2.1 Last (Knoten, API, Modelle) | 1 331 px (vorher, mit der Registry in der zweiten Spalte: 1 598 px) |
| `Modelle` | 3 Modellmatrix, über die volle Breite (die Tabelle braucht ihre 840 px) | 1 000 px (Prüfstand, 3 Modelle) |
| `Threads` | 4 Thread-Registry, **ohne eigenes Scrollfenster** | wächst mit der Registry: 12 Zeilen = 1 364 px, eine Zeile = 102 px |
| `Verlauf` | 5 Entscheidungsstrom, **ohne eigenes Scrollfenster** | 2 111 px bei vollem Ringpuffer (50 Zeilen) |
| `Betrieb` | 6 Betrieb mit 6.1 … 6.6 | 2 329 px aufgeklappt (der Tab klappt ihn auf), 61 px solange er zu ist |
| `Knoten` | 7 Knoten mit 7.1 … 7.3 (Per Adresse aufnehmen, Im Netz suchen, Knoten entfernen) | nicht gemessen |

**Warum `Threads` einen eigenen Tab hat und `Last` (2.1) nicht:** die
Registry wächst mit jedem Gespräch — sie ist die einzige Liste auf der Seite,
deren Länge der Betreiber nicht in der Hand hat, und als Nachbar von `2` hat sie
den Flotten-Tab auf 1 598 px gezogen. `Last` dagegen beantwortet dieselbe
Frage wie `2` — was die Knoten gerade tun —, hat eine feste Höhe (ein Balken je
Knoten) und gehört deshalb neben die Verteilung, nicht in einen eigenen Tab.

**Woher der Tab kommt:** aus dem URL-Hash — `#fleet` (auch die Vorgabe für
einen unbekannten oder fehlenden Hash), `#models`, `#threads`, `#history`,
`#ops`, `#nodes`. `dashboard.js` liest ihn bei jedem Start und bei jedem `hashchange`; er
schreibt ihn über `history.replaceState`, also ohne Verlaufseintrag (der
Zurück-Knopf soll die Seite verlassen, nicht durch sechs Tabs blättern). Kein
`localStorage`: ein gemerkter Tab würde mit der Adresszeile streiten, und ein
Reload mit `#models` muss auf `Modelle` landen, nicht dort, wo man zuletzt war.
Der Tab wird auch nicht aus dem DOM gelesen — der 2-s-Patch ersetzt Knoten, ein
Zustand in einer Klasse wäre nach einem Tick weg.

**Warum die Nummern bleiben:** sie sind die **Lesereihenfolge** innerhalb der
Tabs. `1`, `2`, `2.1` laufen auf dem Flotten-Tab abwärts durch den Bildschirm,
`3` steht auf `Modelle`, `4` auf `Threads`, `5` auf `Verlauf`, `6` mit
`6.1`…`6.6` auf `Betrieb`, `7` mit `7.1`…`7.3` auf `Knoten`. Die Zahlen laufen
lückenlos von 1 bis 7; sie decken sich seit #71 **nicht mehr** mit den Positionen
der Tabs — die Leiste zählt sechs (`1`…`6`), und Tab 6 (`Knoten`) trägt den
Block `7`, weil der Tab angehängt wurde statt die Reihenfolge umzunummerieren.
Sie sind
**nicht** die Nummern der FA-22-Liste: die hat Modelle an zweiter und Verteilung
an dritter Stelle, was auf dem Flotten-Tab rückwärts zählen würde. Die Zuordnung
Seite → FA-22-Punkt steht deshalb als Tabelle in §1. Die Tabs tragen die Namen,
und die kommen aus dem Katalog (`tab.fleet`, `tab.models`, `tab.threads`,
`tab.history`, `tab.ops`, `tab.nodes`).

**Der Spaltenkopf des Verlaufs** klebt unter der Leiste, nicht am Fensterrand:
`.log thead th{top:var(--tabbar-h)}`. Die Höhe der Leiste steht als eine
Variable (`--tabbar-h:45px`, gemessen: 44 px Knopf + 1 px Rand) und nicht in
der Regel — sie ändert sich mit der Typo-Skala, nicht mit dem Log. Auf
schmalen Fenstern (< 820 px) ist die Entscheidungstabelle breiter als die
Spalte; dort scrollt der Verlauf waagerecht in seinem Panel, und der Kopf
steht still (ein `overflow` am Panel würde ihn am Panel statt am Fenster
festmachen).

Gemessen an der Vorlage: **2 662 px** hoch bei 1440 px, **3 769 px** bei 1000 px,
**4 296 px** bei 741 px — in allen drei Fällen ohne waagerechten Überlauf
(`scrollWidth == clientWidth`). Mit Tabs bleibt davon der Tab `Flotte` übrig;
die anderen drei sind kürzer als ein Bildschirm oder werden beim Scrollen von
der klebenden Leiste begleitet.

Die letzte Zeile ist die ehrliche: bei 741 px ist die Seite mit 4 296 px kaum
kürzer als heute (4 948 px). Das ist keine Frage von CSS mehr. Wenn alles
untereinander steht, kostet jede der 29 Modellzeilen und jede der 50
Entscheidungen ihre Höhe. Wer die Seite auch auf schmalen Fenstern kurz haben
will, muss Inhalte zusammenklappen (nicht geladene Modelle, ältere
Entscheidungen) — das ist eine Inhaltsentscheidung für #2, keine
Layoutentscheidung.

### Der Admin-Chip im Kopf (issue #130)

Der Admin-Zustand eines Tabs war bis #130 eine Tatsache ohne Anzeige: der
Schlüssel lag in `sessionStorage['ripple_admin']`, und nur die Betreiberblöcke
wussten davon — ob die Seite gerade schreiben darf, stand nirgends. Der Kopf
trägt deshalb neben der Sprachwahl einen **Chip mit drei Zuständen**: `read-only`
(offener Bügel, gedämpft), `admin` (geschlossener Bügel im Akzent) und
`checking` (während die Prüfung läuft). Der Unterschied liegt in der **Form**, wie
bei den sieben Knotenzuständen: der offene Bügel sitzt versetzt und berührt den
Körper nicht, das hält in Graustufen. Das Schloss ist mit zwei Rahmen gezeichnet,
nicht als Emoji — ein Emoji bringt seine eigene Farbe mit und würde neben
`--accent` schmutzig. Ein Klick öffnet **ein** Passwortfeld darunter (kein
Dialog), `Enter` schickt, `Escape` schließt ohne zu schreiben; das Feld steht in
der Shell, weil der 2-s-Patch es sonst mitten im Tippen ersetzen würde (dieselbe
Regel wie im Knoten-Tab, #71).

**Die Verifikation kommt vor der Anzeige.** Ein Chip, der `admin` sagt, weil ein
String in einem Storage steht, wäre eine Anzeige ohne Messung — und ein falscher
Schlüssel würde beim nächsten Reload wie ein funktionierender aussehen. Deshalb
geht der getippte Schlüssel zuerst an `GET /admin/models` (die billigste Frage,
die nur ein gültiger Schlüssel mit 200 beantwortet: Locks lesen, nichts
schreiben), und **erst nach dem 200** landet er in `sessionStorage`. Ein 401
lässt das Feld offen und sagt es (`admin.rejected`), jeder andere Fehler zeigt
die Meldung des Servers wörtlich; geschrieben wird in beiden Fällen nichts.
Dieselbe Prüfung gilt für einen Schlüssel, der aus `/keys` schon im Tab lag: sie
hängt sich an den einen `/admin/models`-Aufruf, den der Start ohnehin für die
Machbarkeit der Schlösser macht (#126) — ein Request, zwei Antworten, und der
2-s-Takt bleibt bei seinen drei Endpunkten. Was dort nicht mit 200 antwortet,
wird gelöscht statt behauptet. Nach dem Erfolg werden die keyed-Blöcke über
denselben `render()`-Weg neu gezeichnet wie ein Tick (kein Reload); Abmelden
löscht den Schlüssel und macht sie über denselben Weg wieder inert. Der
Schlüssel selbst steht nie im DOM, nie in der URL und in keinem Log — er geht als
`Authorization: Bearer` hinaus, über `adminApi()`, den einen Ort, an dem die
Seite diesen Header baut.

### Der mtime steht in der URL (issue #145)

Die zwei statischen Dateien tragen seit dem 21.11. ihren Änderungszeitpunkt als
Query: `/static/dashboard.css?v=<mtime>` und `/static/dashboard.js?v=<mtime>`.
`StaticFiles` schickt `ETag` und `Last-Modified`, aber kein `Cache-Control`;
damit entscheidet die Heuristik des Browsers, ob ein normales Neuladen überhaupt
fragt. Am 21.11. stand nach einem Fix weiter die alte Summenfarbe auf dem Schirm,
obwohl der Server die neue Datei längst auslieferte (per md5 verglichen) — der
Betreiber hätte den Cache von Hand leeren müssen. Mit dem mtime in der URL ist
jede Änderung eine neue URL; das ist die einzige Sorte Cache, die ein Browser
nicht ignorieren kann. Eine fehlende Datei ist kein Fehler: `_asset_version()`
schreibt dann `0`, und die Seite lädt weiter.

## 7. Der Entscheidungsstrom

Die letzten 50 Entscheidungen sind ein **Protokoll**, kein Bericht. Deshalb:

- **stehender Spaltenkopf**, seit #56 unter der klebenden Tab-Leiste statt am
  Fensterrand, und **kein eigenes Scrollfenster mehr**: der Verlauf hat einen
  eigenen Tab, also scrollt die Seite. Vorher waren es 560 px Fenster für 50
  Zeilen × 27 px = 1 350 px Inhalt.
- **Zeit rechtsbündig**, damit die Minuten untereinander stehen.
- **Grund als Chip mit Erklärung.** Der Chip sagt `thread` oder `ephemeral`;
  der Tooltip sagt, was das bedeutet (Tabelle unten). Das Wort allein ist eine
  Vokabel, kein Grund.
- **Dauer mit relativem Balken.** Die Zahl sagt, wie lange es dauerte; der
  Balken (46 px, relativ zum längsten Wert im Puffer) sagt, ob das viel war.
  Ohne den Balken muss man 50 Zahlen vergleichen, um einen Ausreißer zu finden.
- **Status als Punkt plus Code.** Grün ab 200, bernstein ab 400, zinnober ab
  500. Der Punkt ist schneller als die Zahl und die Zahl ist eindeutig.
- **Fußzeile mit Median und p90** — die zwei Zahlen, die man aus 50 Zeilen
  sonst selbst ausrechnet.

## 8. Tooltips

Jeder Tooltip hat drei Teile: **Name — Definition — Quelle**, wobei die Quelle
immer den Endpunkt und den Feldpfad nennt.

```
inflight — Anfragen, die in diesem Moment auf diesem Knoten laufen.
Quelle: /healthz → hosts[].inflight
```

Umgesetzt als reines CSS (`::after` mit `attr(data-tip)`), ohne JavaScript:
rechtsbündige Zellen und die rechte Spalte öffnen nach links, damit die
Erklärung nicht aus dem Fenster läuft. Kein `title`-Attribut daneben — sonst
zeigt der Browser zwei Tooltips.

**Zur Quelle.** Der Issue-Text nennt `/healthz`, `/stats` und
`/admin/api/models`. Die Seite liest die ersten beiden; `/admin/api/models` wird
von RIPPLE nicht abgefragt. Die Tooltips nennen deshalb den Feldpfad im
Endpunkt, den die Seite tatsächlich liest, und dort, wo es zählt, den oMLX-
Ursprung in Klammern:

| Anzeige | kommt aus | ursprünglich aus |
|---|---|---|
| Speicher (gemessen/geschätzt), RTT, Knotenidentität | `/healthz` | oMLX `/v1/models/status`, `/health`, `/admin/api/device-info` (`owner_hash`; `/api/cluster/node_id` nur noch Cluster-ID und Rückfall, #284) |
| Modellliste, Kontextlänge | `/healthz` | oMLX `/v1/models` |
| geladen, Größe geschätzt/gemessen | `/healthz` | oMLX `/v1/models/status` |
| Threads, Verteilung, Zähler | `/healthz`, `/stats` | RIPPLE selbst |

Wer den Tooltip liest, soll wissen, **welche Maschine die Zahl behauptet** —
eine Größe aus `/v1/models/status` ist eine Angabe von oMLX, keine Messung von
RIPPLE.


### Knotenkarte (Flotte)

| Kennzahl | Definition | Quelle |
|---|---|---|
| **Zustand** | Ergebnis der letzten Erreichbarkeitsprüfung: antwortet der Knoten, stimmt seine Identität, flappt er? | `/healthz → hosts[].state` |
| **Adresse** | Adresse, über die RIPPLE den Knoten gerade anspricht, eine der für ihn erklärten Adressen. Die Alternativen sind ein Rückfall, kein Site-Wechsel: RIPPLE prüft sie alle gleichzeitig und nimmt die erste brauchbare in der Prüfreihenfolge (zuerst die im selben Netz) — nicht die schnellste —, und bei einem Cluster folgt es dem Member, der bedient. Ein Site ist ein Etikett, keine Routing-Regel — die Platzierung liest sie nie. | `/healthz → hosts[].address, addresses[]` |
| **Adresswechsel** | Wie oft sich seit dem Start die Adresse geändert hat, mit der RIPPLE den Knoten anspricht: ein Rückfall auf eine andere Adresse desselben Knotens und bei einem Cluster der Wechsel des bedienenden Members auf eine andere Maschine. | `/healthz → hosts[].addr_switches` |
| **oMLX-Version** | Version, die der Knoten über seine eigene Statusantwort meldet. Steht im Fuß in `--fg` — dem einzigen Wert dort im vollen Vordergrundton, weil sie als einzige etwas über den Stand des Knotens sagt (#145). | `/healthz → hosts[].version (oMLX /api/status, Rückfall /api/cluster/node_id)` |
| **Maschine** | Chip und Variante („M5 Ultra"), GPU-Kerne, Arbeitsspeicher und die Laderate, die der Knoten auf seinem eigenen Speicher gemessen hat (1 ÷ Sekunden pro GB, als GB/s). Davor stehen die ersten acht Zeichen der `node_id`: der Name identifiziert den Knoten nicht — alpha wurde als Klon von beta geboren und heisst im Netz weiter `MacStudio-von-the operator.local`, zwei Karten können also denselben Namen tragen. Dazu der Cache (#286): `Cache {v} GB` nennt die heiße Größe, `Cache off` steht nur bei `enabled: false`, sonst `—`; der Tooltip nennt den SSD-Cache mit Größe und Verzeichnis (`fleet.hw_cache`, `fleet.hw_cache_off`, `fleet.hw_cache_ssd`, `fleet.hw_cache_tip`). Ein Strich heisst, dass der Knoten es nicht gemeldet hat (ältere oMLX, fremdes Backend); eine 0 wäre eine Messung, die es nicht gibt (hw-card). | `/healthz → hosts[].hardware, hosts[].hardware.cache (oMLX /admin/api/device-info, /v1/models/status → load_seconds_per_gb_estimate)` |
| **Memory-Guard** | Ob der Knoten ein Laden ablehnt, wenn der Speicher über die harte Grenze laufen würde — HTTP 507 statt Eviction. | `/healthz → hosts[].guard_enabled` |
| **belegter Speicher** | Gemessener Modellspeicher der residenten Gewichte auf diesem Knoten — Summe der tatsächlichen Größen nach dem Laden, nicht der gesamte RAM des Rechners. | `/healthz → hosts[].used_bytes_measured (Summe models[].hosts[].actual_size, oMLX /v1/models/status)` |
| **belegter Speicher, geschätzt** | Summe der geschätzten Modellgrößen auf diesem Knoten — der Wert, mit dem oMLX und der Guard rechnen. | `/healthz → hosts[].used_bytes (oMLX /health → engine_pool.current_model_memory)` |
| **Decke** | Obergrenze, gegen die der Guard prüft; darüber wird nichts mehr geladen. | `/healthz → hosts[].ceiling_bytes (oMLX /health)` |
| **Belegung** | gemessener belegter Speicher geteilt durch die Decke. | `berechnet: used_bytes_measured / ceiling_bytes` |
| **Reserve** | Decke minus gemessener belegter Speicher: so viel Platz ist noch da, bevor der Guard zuschlägt. | `berechnet: ceiling_bytes − used_bytes_measured` |
| **harte Grenze** | Anteil der Decke, ab dem der Guard ein Laden verweigert. Gestrichelt im Balken. Der Guard rechnet mit der Schätzung, nicht mit der Messung. | `/healthz → hosts[].hard_threshold × ceiling_bytes` |
| **inflight** | Anfragen, die in diesem Moment auf diesem Knoten laufen. | `/healthz → hosts[].inflight` |
| **max. inflight** | Obergrenze gleichzeitiger Anfragen; darüber spillt RIPPLE auf den anderen Knoten (FA-5). Aufgelöst in einer Reihenfolge: Betreiber-Override (`config.yaml`), sonst `scheduler.max_concurrent_requests` des Knotens, sonst RIPPLEs Vorgabe 8; `max_inflight_source` sagt `config`, `node` oder `default`. | `/healthz → hosts[].max_inflight, hosts[].max_inflight_source` |
| **Spill-Schwelle** | Ab dieser Zahl laufender Anfragen gilt der Knoten als voll und neue Arbeit geht bevorzugt woandershin. | `/healthz → hosts[].spill_threshold` |
| **Thread-Slots** | Belegte Slots: Gespräche, die diesem Knoten zugeordnet sind und ihren Prefix-Cache dort halten. Die Zelle zeigt **eine** Angabe (belegt / maximal); wie sie sich auf arbeitende, ruhende und stille Threads verteilt, steht im Tooltip (`1 arbeitend · 2 ruhend · davon 1 still`, #93). | `/healthz → hosts[].thread_slots`, `threads.registry[]` |
| **Kurve** | Die Nebenläufigkeitsstufen, für die dieser Knoten eine gemessene Dekodierrate hat — als Spanne (`1–4`), als Liste bei einer Lücke (`1, 3`) oder `—` für keine. Sie sagt Vollständigkeit, nicht Geschwindigkeit: was fehlt, kann der Optimierer nicht bepreisen (#210). | `/healthz → hosts[].curve_levels` |
| **max. Threads** | Wie viele Thread-Slots der Knoten führen darf. | `/healthz → hosts[].max_threads` |
| **Zielanteil** | Anteil der Thread-Slots, den dieser Knoten nach seiner Gewichtung bekommen soll (M5 3 : M3 2). | `/healthz → hosts[].target_share` |
| **relative Last** | Anteil der Einzelstrom-Rate, der gerade verloren geht: `1 − aktuelle Rate / Einzelstrom-Rate`. 0 % heißt, die Maschine liefert noch ihre Einzelstrom-Geschwindigkeit; `—` heißt noch nicht gemessen. | `/healthz → hosts[].relative_load` |
| **RTT** | Gemessene Antwortzeit eines Probe-Requests zu diesem Knoten; ein WAN-Knoten wäre hier sofort sichtbar. | `/healthz → hosts[].rtt_ms` |
| **tok/s gesamt** | Die Rate des **Knotens**: die Summe über die Modelle, die er im Bucket gefahren hat, im Vordergrundton. Die Unterzeile nennt das Alter dieser Zahl und, wenn sie nicht glatt ist, ihr Zustandswort — `gehalten`, `unvollständig` oder `arbeitet, Rate unbekannt` (#237). Eine Rate **je Anfrage** steht hier nicht mehr: `total / n` über mehrere Modelle mittelt ein 400-GB-Modell mit einem 9B und beschreibt keins von beiden; sie steht je Modell in der Verteilung, wo das Modell einen Namen hat. Die kalibrierte Kapazität der Maschine ist keine Rate eines Modells; sie steht im Tooltip der tok/s-Zelle der Modelltabelle (§5), nicht in der Karte. | `/healthz → hosts[].series_node (total, age_s, rate_age_s, partial, unrated_n)` |
| **Messproben** | Wie viele abgeschlossene Anfragen in die Rate eingehen; unter zehn ist die Zahl eine Momentaufnahme. | `/healthz → hosts[].metrics[<modell>].tg_samples` |
| **Messalter** | Wie lange die letzte Messung zurückliegt. Eine Rate von vor einer Stunde ist keine Aussage über jetzt. | `/healthz → hosts[].metrics[<modell>].measured_at` |
| **Anfragen** | Anfragen, die RIPPLE seit dem Start an diesen Knoten geschickt hat. | `/healthz → hosts[].requests_total` |
| **Fehler** | Fehlgeschlagene Anfragen an diesen Knoten seit dem Start. | `/healthz → hosts[].errors_total` |
| **Modelle verfügbar** | Modelle, die der Knoten anbietet — nicht: gerade geladen. | `/healthz → hosts[].models_available` |

**Fünf gleich breite Zellen, eine Rate (issue #145, die fünfte seit #210, eine
weniger seit #237).** Die Karte trug vier Kennzahlen und **eine** tok/s-Zahl —
die geglättete Rate je Anfrage —, die Cache-Zelle darunter über die volle
Breite. Seit #145 stehen Zellen gleicher Breite nebeneinander, seit #210 waren
es sechs (`inflight`, `thread slots`, `Kurve`, `RTT`, `tok/s je Thread`,
`tok/s gesamt`); seit #237 sind es fünf: die Zelle `tok/s je Thread` ist weg,
und mit ihr die zweite Rate. Die Karte trägt **eine** Rate, die des Knotens,
und sie kommt aus `hosts[].series_node`, aus dem neuesten Bucket, in dem
irgendein Modell eine Probe hat. Die Cache-Zelle bleibt die volle Zeile
darunter. Die längste Unterzeile („Ziel 60 % · Last 0,36") braucht gemessen
130 px und darf deshalb umbrechen — sie ist die kleinste Zeile der Karte, und
zwei Zeilen kosten Höhe nur dort, wo der Text sie braucht. Die Karten bleiben
pixelgleich, weil beide Knoten dieselbe Beschriftung tragen.

Die alte Regel — beide Raten aus **demselben** Bucket, dem letzten mit einer
`total`-Probe, weil `lastNum()` je Reihe im Leerlauf „0,0" neben „23,9" aus
einem 20 s alten Bucket zeigte — ist mit der zweiten Zelle nicht verschwunden,
sondern umgezogen: sie gilt jetzt je Modell in der Verteilung, wo `tok/s` und
`tok/s je Anfrage` eines Modells aus demselben Bucket kommen. Auf der Karte
gibt es nichts mehr, womit sich eine Rate widersprechen könnte; was dort
bleibt, ist der eine Bucket, den `series_node` nennt, und das Alter, das daran
hängt.

Die Wartungsfarbe `--maint` ging mit der Zelle. Der Zustand der Rate steht
jetzt als **Wort** in der Unterzeile (`gehalten`, `unvollständig`,
`arbeitet, Rate unbekannt`), und das ist keine Ausnahme von der Farbregel,
sondern ihre Wiederherstellung: §3 lässt Farbe auf einem Datenelement nur als
Zustand zu, und `--maint` war die eine, an eine Zelle gebundene Ausnahme
(Betreiberwunsch 21.11., #145). Ohne die Zelle gibt es keinen Grund mehr, einen
Datenwert zu färben — und einen Zustand, der aus einem Wort besteht, mit einer
Farbe zu versehen, wäre genau die Dekoration, die die Regel verbietet.

**Relative Last neben dem Gewicht (issue #80).** Das Gewicht ist die **Absicht**:
`target_share` sagt, welchen Anteil der Thread-Slots der Optimierer diesem Knoten
zudenkt. Die relative Last ist die **Wirklichkeit**: `1 − aktuelle Rate /
Einzelstrom-Rate`, also der Anteil der Einzelstrom-Rate, der gerade verloren
geht, weil sich mehrere Ströme eine Maschine teilen. Beide stehen in derselben
Unterzeile der Slots-Zelle (`target 60 % · 16 %`) — nebeneinander, weil erst der
Vergleich die Frage beantwortet, ob ein Knoten bekommt, was ihm zugedacht ist;
untereinander wären es zwei Aussagen ohne Bezug, und eine zweite Zeile hätte die
Karte wachsen lassen, deren Platz der Fahrtenschreiber schon verbraucht hat.

Die Last steht dort **ohne Wort**, nur als Zahl: in einer Viertel-Karte (150 px
bei 1440) sind zwei Wörter nicht in jeder der 16 Sprachen unterzubringen —
griechisch „στόχος 100 % · φόρτος 100 %" misst 171 px, russisch und polnisch
fehlten 19/17 px. Das Wort steht im Tooltip der Zelle, den beide Zahlen teilen
(`slots`, `max_threads`, `target_share`, `relative_load`), die Erklärung in
`tip.relative_load`. Der Preis ist benannt: zwei Prozentzahlen nebeneinander sind
nicht selbsterklärend, und der Tooltip ist der Ort, an dem das Wort steht. Die
Alternative — ungleiche Spalten, damit beide Wörter passen — wurde verworfen,
weil die zwei Host-Karten dann nicht mehr pixelgleich sind; die Karten sind das
Vergleichsbild.

Ein `—` heißt **noch nicht gemessen**, nicht „null Last": ohne Messung ist über
die Maschine nichts gesagt, und eine 0 wäre genau diese Aussage. Die Zahl trägt
tabellarische Ziffern, damit sie beim 2-s-Patch nicht springt.

**Alter der Messung (issue #80).** Die Unterzeile der tok/s-Zelle trug das Alter
in **rohen Sekunden** — `32018569 s ago` — und daneben die Probenzahl. Beides
zusammen war in sieben der 16 Sprachen breiter als die 149,6-px-Zelle (polnisch
+78 px, französisch +62 px, englisch +39 px), und weil die Zeile mit Ellipse
abschneidet, las der Operator „86,400 s ago" statt „1 d ago". Das Alter wird
deshalb in der Einheit gelesen, in der man es liest: `fleet.ago_s` unter einer
Minute, `fleet.ago_min` unter einer Stunde, `fleet.ago_h` unter einem Tag,
`fleet.ago_d` darüber. Bis 5 s bleibt es `fleet.now` („just now"), weil „0 s ago"
keine Messung ist, sondern ein Moment. Die Grenzen sind die des Kalenders
(60/60/24), und `Math.floor` schneidet ab, statt „1,5 d" zu behaupten — die
Messung hat keine halben Tage. Der Sentinel 32 018 569 s („nie gemessen, aber die
Zeile existiert") liest sich als `370 d`.

Die **Probenzahl** steht seitdem im Tooltip der Zelle, nicht mehr in der Zeile:
zwei Angaben passen in einer Viertel-Karte in keiner Sprache, eine schon —
dieselbe Regel wie bei der relativen Last darüber. Der Tip ist derselbe Layer wie
jeder andere (`data-tip`), und er sagt weiterhin, wie viele abgeschlossene
Anfragen in die Rate eingegangen sind (`fleet.samples`). Alle 16 Kataloge tragen
die vier Einheiten-Ids; `fleet.ago` gibt es nicht mehr, damit die Sekunden nicht
zurückkommen. Das Grid stand bis #145 bei `repeat(4,minmax(0,1fr))` — der Text war
die Ursache, nicht die Spalte; seit den Rate-Zellen und der Kurve (#210) stand es bei
`repeat(6,minmax(0,1fr))`, und seit #237, mit der einen Rate-Zelle, bei
`repeat(5,minmax(0,1fr))` (siehe „Fünf gleich breite Zellen" oben).

### Die Kurve und die Meldung, wenn sie fehlt (issue #210)

Eine Flotte kann gesund sein und trotzdem keinen Thread verschieben: jede Zahl auf der
Seite ist in Ordnung, der Verkehr liegt auf einem Knoten, und der Grund stand bisher
nur im Log — ein Nebenläufigkeitsgrad, den niemand gemessen hat. Genau das ist der
Fall, den die Seite nicht verschweigen darf, weil er wie ein funktionierendes System
aussieht. Seit #218 gibt es dafür keinen Banner mehr: eine Bewegung wird aus den
Stufen bepreist, die die Flotte hat oder nimmt, ein unvollständiger Kurvenstand ist
kein Befund und nichts, was der Betreiber beheben müsste. `dashboard.js` liest
`h.migration` nicht mehr, und `tests/test_dashboard.py` prüft, dass kein
`migration`-Zustand mehr einen Banner erzeugt.

**Der Banner — seit #218 weg.** Über den Karten stand früher `Thread-Migration kann
nicht greifen: {reason}`, solange `migration.enabled` galt und `ready` nicht `ready`
war. Der Satz nannte Knoten, Modell und die fehlenden Stufen; zwei Zustände bekamen
bewusst keinen Banner (`enabled: false` ist eine Entscheidung, `ready: ready` der
Arbeitszustand). Mit #218 ist die Meldung entfallen.

**Die Zelle.** Die Karte trägt eine eigene Kennzahl, `Kurve` — seit #210 die
sechste Zelle, seit #237 die dritte von fünf: die Stufen, für die
dieser Knoten eine gemessene Dekodierrate hat — `1–4` als Spanne, `1, 3` bei einer
Lücke, `—` für keine. Eine Zahl in der Zelle, der Satz im Tooltip, dieselbe Regel wie
bei der relativen Last: eine Zelle dieser Breite trägt in keiner der 16 Sprachen einen
zweiten Wert, und die Karten bleiben pixelgleich, weil die Beschriftung überall
dieselbe ist. Die Zelle sagt Vollständigkeit, nicht Geschwindigkeit; die Raten selbst
stehen in keiner Zelle, weil ein Preis pro Stufe die Karte in eine Tabelle verwandeln
würde. Der Tooltip nennt Definition und Feld (`tip.curve_levels`, `/healthz →
hosts[].curve_levels`), und `—` heißt keine Messung, nicht Stufe null.

### Ein Ladevorgang, den RIPPLE nicht gestartet hat (issue #249)

oMLX hat eine eigene Admin-API — Web-UI, Menubar, ein Skript mit dem
Haupt-Schlüssel —, und was dort geladen wird, läuft an RIPPLE vorbei. Am 10.12.2026
standen drei solche Aufrufe im oMLX-Log; RIPPLEs Seite sagte nichts, und der
Betreiber konnte auf der einen Fläche, die die Flotte zeigt, seine eigene Tat nicht
sehen. Der Zustand war da (`loading_external … source=omlx`), aber nur im Log und
als kleines `src`-Kürzel in der Knotenkarte — und das Kürzel sagt „oMLX", nicht
„nicht von RIPPLE".

**Der Banner.** `/healthz → hosts[].load` trägt je Knoten `{model, source, foreign,
size_gb, started_at, eta_s}`; `foreign: true` heißt: diese Ladung hat RIPPLE nicht
gestartet. Der Satz nennt Modell, Größe, Knoten und seit wann, eine Zeile je
fremder Ladung, über den Karten — ohne Ton, ohne Dialog, ohne Knopf. Er kommt aus
dem laufenden Zustand und nicht aus einem Ereignis, verschwindet also von selbst,
wenn die Ladung endet, und weil `renderBanners` ihn baut, steht er auf jedem Tab.
Eine Zeile in der Modelltabelle war die Alternative: sie hätte nur die Flotte
erreicht und wäre zwischen den Modellzeilen untergegangen — die Aussage gilt der
Flotte, nicht einem Modell. Kein Alarm: der Betreiber ist nicht schuld, er soll es
wissen.

### Die Banner der Messfenster und der Preis-Angebote (issue #281, #292, #300)

Drei Zustände der Flotte stehen seit #281/#292/#300 als Banner über den Karten,
alle aus dem laufenden `/healthz`-Abzug und nicht aus einem Ereignis — sie
verschwinden von selbst, wenn der Zustand endet. `renderBanners` baut sie auf
jedem Tab.

**Das Messfenster (`banner.quiet`, `banner.quiet_reason`, #283).** Ist
`/healthz → quiet.open` gesetzt, nennt der Banner das Ende (`until`), die
Restzeit (`seconds_left`, als Minuten gelesen), die bedienten Schlüssel (`keys`)
und die Zahl der abgewiesenen Anfragen (`refused`); `quiet.reason` steht als
eigener Satz (`banner.quiet_reason`) daneben. Der Countdown kommt aus
`seconds_left` des jeweiligen Abrufs — kein eigener Takt, keine zweite Uhr.
Geöffnet wird das Fenster mit `ripple quiet open` oder `POST /admin/quiet`, es
endet über seinen gespeicherten Endzeitpunkt von selbst; ein geschlossenes
Fenster ist keine Zeile.

**Das Kalibrier-Angebot (`banner.calibration*`, #292).**
`/healthz → calibration` trägt die ungepreisten `(Knoten, Chat-Modell mit >= 2
Anbietern)`-Paare in `pairs`, den Folgensatz (`consequence`), die Größe der
einen Messung (`tokens`, 16 000) und die abgelehnten Paare (`declined`). Der
Banner nennt die Paare, die Token-Größe und das Kommando, das die Tour startet
(`ripple calibrate --prefill`, #316), sein
Werkzeugtip ist `banner.calibration_consequence` — derselbe Satz, den
`ripple doctor` zitiert —, und je Paar steht ein Ablehnen-Knopf
(`banner.calibration_decline`), der `POST /admin/calibration/decline` schickt
(ohne Admin-Schlüssel deaktiviert). Ein abgelehntes Paar fällt aus `pairs` und
damit aus dem Banner, bleibt aber ungepreist.

**Die Nutzmodell-Raten (`banner.utility_rates`, #300).**
`calibration.utility` nennt die Embedding-/Reranker-Paare ohne pp-Preis,
`calibration.utility_minutes` die kalten Minuten, die der Schätzer noch braucht.
Der Banner ist eine Auskunft ohne Knopf und ohne Ablehnen: die Tour besucht kein
Nutzmodell, sein Anteil fällt bis genug kalte Minuten da sind auf die Gewichtung
zurück (`source: estimated`). Seit #315 nennt er den Ausweg: `POST
/admin/nodes/<node>/load_keys` mit `model` und `pp_tps` im Body — derselbe Satz
steht in `ripple doctor`s `utility`-Zeile; die Seite hat für die Load-Keys
absichtlich kein Bedienelement.

### Der Fahrtenschreiber je Knoten (issue #83)

Die Karte sagte bisher nur den Moment: 18,3 tok/s, 5 in flight. Ob das gut ist,
besser wird oder das Ende eines Einbruchs, stand nirgends. Eine Linie über das
Fenster beantwortet es — eine Aufzeichnung, kein Momentbild.

**Eine Linie, eine Aussage**

Die Kurve zeichnet **eine** Linie: `series_node.total`, die Rate des Knotens,
also die Summe über die Modelle, die er in diesem Bucket gefahren hat. Sie kommt
fertig aus `/healthz` (`hosts[].series_node`); die Summe wird in
`ripple/stats.py:node_series` **einmal** gerechnet und auf der Seite nicht
nachgeholt. `total = n · rate` je Modell bleibt, wo es war — in der Reihe des
Modells, aus der `rate_h(n)` seine Preise liest.

Die zweite Linie ist weg, und mit ihr die Tabelle der zwei Stricharten. Was an
ihre Stelle getreten ist, ist **keine** Ersatzlinie, sondern eine Lücke und ein
Wort:

- **Eine Lücke, wo ein Bucket keine Rate hat.** Hat der Knoten in einem Bucket
  gearbeitet, aber für keines der Modelle eine Rate (`total` ist `null`,
  `n` nicht), dann ist dort kein Punkt — dieselbe Regel wie bei einer fehlenden
  Probe. Gezeichnet wird der Stift abgesetzt, nicht eine Null.
- **Das Wort in der Zelle darüber.** `unvollständig` (ein Modell lief ohne
  Rate), `arbeitet, Rate unbekannt` (keine Rate, aber Arbeit) oder `gehalten`
  (die letzte Rate wurde über eine laufende Generation hinweg getragen) sagen,
  was die Linie an dieser Stelle verschweigt. Die Fläche trägt keinen Tooltip;
  ein Zustand auf ihr wäre unerklärt, und der Zustand gehört zur Zahl.

**Was die Form heißt**

| Bild | Lesart |
|---|---|
| die Linie springt | Last ist angekommen oder gegangen |
| die Linie springt, `n` unverändert | ein Rebalance hat stattgefunden — das ist der Fahrtenschreiber |
| die Linie fällt, `n` unverändert | der Knoten ist langsamer geworden aus einem Grund außerhalb von RIPPLE: Speicherdruck, Wärme, ein fremder Prozess |
| die Linie flach, `inflight` steigt | Ströme stapeln sich ohne Gewinn — genau der Fall, für den #80 (der Optimierer) existiert |
| die Linie springt nach oben, ohne dass mehr Arbeit da ist | ein Modellwechsel: ein leichtes Modell liefert mehr tok/s bei gleicher Last (siehe „Warum die Summe") |

**Die Lücke bleibt eine Lücke.** Ein Bucket ohne Probe ist im Vertrag `null`, und
`null` setzt beim Zeichnen den Stift ab: der nächste echte Punkt beginnt einen
neuen Teilpfad (`M`), es gibt keine gerade Verbindung über die Lücke und keine
Interpolation. Ein Neustart leert den Ringpuffer; die Kurve beginnt dann neu,
statt einen Absturz zu behaupten, den es nicht gab. Dieselbe Regel gilt für eine
fehlende oder leere `series_node`: die Karte zeichnet **nichts** — kein leerer
Rahmen, keine Nulllinie.

Zwei Zustände, die von außen gleich aussehen, brauchen zwei Sätze, und deshalb
zwei ids: ein wirklich leeres Fenster sagt `fleet.series_empty` („keine Messung
seit dem Neustart"), ein Fenster mit Proben und ohne eine einzige Rate sagt
`fleet.series_no_rate` („keine Rate im Fenster"). Der zweite Fall ist der
Knoten, der arbeitet — ihn als leer zu beschriften wäre die Unwahrheit, die
diese Änderung beseitigt.

Welche Rate überhaupt als Probe zählt, steht unter *Was ein blinkender Punkt
verspricht*: nur eine, die in den letzten 60 s gemessen wurde.

**Achse, Maßstab, Höhe.** Die Linie hat eine lineare Skala von 0 bis zum
höchsten Wert des Fensters; es gibt kein Gitternetz und keine Skalenstriche.
Beschriftet ist nur, was eine Zahl trägt: die Einheit `tok/s` links oben und das
Fenster rechts (`15 min`, bei krummen Fenstern `90 s`). Der Spitzenwert wird
nicht gedruckt — die Zahl für „jetzt" steht in der tok/s-Zelle der Karte
direkt darüber, und die Grafik ist die Form, nicht die Tabelle. Der Block ist
**60 px** hoch (14 px Kopfzeile mit Einheit, Legende und Fenster + 46 px Fläche);
mit 2 px Abstand darüber belegt er 62 px — 6 px mehr als die 56 px aus #83. Die
46 px sind #145: 34 px war die Höhe, die der Tab „ohne zu wachsen" hatte, aber bei
zwei Reihen im Verhältnis 1,5 lagen sie 8 px auseinander, und die Trennung war
nicht ablesbar. Mit einer Reihe trägt die Höhe die Form allein; sie bleibt, weil
46 px die Höhe ist, in der eine Flanke überhaupt als Flanke zu lesen ist.

**Die Null ist die Trennlinie der Karte (issue #145).** Die Fläche hat kein
unteres Padding mehr; ihre Unterkante ist die `border-top` des Fußes. Vorher lagen
6 px Padding plus die 3 px Fußluft des viewBox zwischen echter Null und der Linie,
die das Auge als Horizont nimmt — der Betreiber las die graue Linie als Null, sie
lag 9 px darunter, und die zwei Reihen wirkten wie zwei Skalen. Jetzt ist die
Linie, die man sieht, die Null: ein Wert von 0 verschmilzt mit ihr, was für „kein
Verkehr" das richtige Bild ist. Dieselbe Linie ist einen Ton heller als die
übrigen (`--line-2` statt `--line`), damit sie als Achse liest und nicht als
Dekoration.

**Eine Linie, eine Farbe.** Mit der zweiten Linie ist die Strichart als Träger
einer Aussage weggefallen: es gibt nichts mehr zu unterscheiden, also ist die
Linie durchgezogen (`--load`, 1,5 px, `non-scaling-stroke`), und das Muster in
der Legendenmarke ist dasselbe wie die Linie, weil es nur eine gibt. Die
Graustufen-Frage, die #83 gestellt hat, stellt sich damit nicht mehr — sie war
die Folge zweier Linien, nicht eine Eigenschaft der Kurve. Die Wartungsfarbe,
die vorher an der zweiten Linie und an der Zelle `tok/s je Thread` hing, steht
auf keinem Datenelement der Karte mehr; was sie sagte, sagt das Zustandswort
neben der Zahl.

**Gezeichnet wird der Knoten.** `hosts[].series` bleibt je Modell ein Eintrag,
weil sich `rate(n)` je Modell unterscheidet und `rate_h(n)` seine Preise aus
dieser Reihe liest. Die Karte zeichnet aber nicht mehr einen dieser Einträge,
sondern `hosts[].series_node` — die Summe über die Modelle, die der Knoten im
Bucket gefahren hat. Damit gibt es keine Wahl mehr, die man falsch treffen kann:
kein „das Modell der Karte", kein Rückfall auf den ersten Eintrag, wenn die
Karte keine Messung hat.

**Warum die Summe, und warum keine Farbe je Modell.** Durchsatz ist über Modelle
**additiv**: wenn A mit 60 tok/s dekodiert und B mit 30, dann hat der Knoten in
dieser Sekunde 90 Token produziert. Genau das fragt „wie beschäftigt ist dieser
Knoten", und es ist die einzige Zahl auf der Karte, die von der Maschine handelt
und nicht von einem Modell, das nirgends genannt ist.

Was die Summe **nicht** ist, gehört daneben geschrieben, weil die Zahl sonst
mehr verspricht, als sie hält: sie ist kein Maß für **Last**. Ein Token eines
400-GB-Modells und ein Token eines 9B-Modells sind nicht dieselbe Arbeit, und
ein Modellwechsel bewegt die Summe in die falsche Richtung — DeepSeek fällt von
40 auf 30 tok/s, während eine Qwen-Anfrage 100 tok/s beisteuert, und die Summe
**steigt**, obwohl die schwere Arbeit 25 % langsamer geworden ist. Die Summe
misst erzeugten Text, nicht ausgelastete Maschine.

Eine Farbe je Modell auf der gemeinsamen Fläche wurde erwogen und verworfen.
Farbe trägt auf dieser Seite Zustand, nie Identität (§3), und eine Farbe je
Modell würde genau das tun: sie wäre der einzige Träger einer Aussage, die keine
Zustandsaussage ist. Dazu der praktische Teil: im Leerlauf stapelten sich eine
flache Linie je geladenem Modell auf der Nulllinie — mehrere Linien, die alle
dasselbe sagen, und keine, die man auseinanderhalten kann, weil sie
übereinanderliegen. Die Zuordnung Modell → Rate steht dort, wo das Modell einen
Namen hat: in der Verteilung.

**Warum der Fahrtenschreiber vorerst bleibt und was ihn ablösen würde.** Die
ehrliche Kurve der **Last** ist Nebenläufigkeit gegen `max_inflight`: eine Zahl
von Strömen, keine Rate. Sie ist die einzige Größe auf dieser Karte, die weder
`gehalten` noch eine Schätzung braucht — `n` ist gezählt, nicht hochgerechnet —,
sie geht bei einer ersten Anfrage nicht leer aus, und sie fällt bei einem
Modellwechsel nicht um 80 %, weil sie nicht von tok/s abhängt. Sie ist trotzdem
**nicht** Teil dieser Änderung, und zwar nicht aus Zeitmangel: sie ändert, *was*
die Kurve ist — die Einheit, die Skala (0 bis `max_inflight`), die Lesart und
den Vergleich mit der Zelle darüber. Das ist eine Produktentscheidung mit eigener
Issue (Follow-up A), kein Defekt dieser hier. Wer sie später vorschlägt, soll
den Grund hier finden und nicht den Eindruck, die Summe sei aus Versehen
geblieben.

**Warum `<svg>` und nicht `<canvas>`.** Die Karte ist eine Zeichenkette, und ein
SVG ist Teil dieser Zeichenkette: kein zweiter Zeichenschritt nach dem Patch,
keine Breitenmessung, kein `devicePixelRatio`, kein `ResizeObserver`.
`width:100%` und `preserveAspectRatio="none"` folgen der Karte von selbst, und
`vector-effect="non-scaling-stroke"` hält die Strichbreite (1,5 px) in Pixeln —
die Linie bleibt auch in einer breiten Karte eine Linie und wird nicht mit ihr
in die Breite gezogen.

**Die Kataloge.** Eine id für die Linie, in allen 16 Katalogen:
`fleet.series_total`. `fleet.series_per_thread` bleibt im Katalog, aber die
Karte liest es nicht mehr — die Verteilung braucht es je Modell. Dazu die ids
der Zustandswörter, die die Zelle tragen kann (`fleet.rate_held`,
`fleet.rate_unrated`, `fleet.rate_busy_unknown`) und die zwei Sätze für ein
Fenster ohne Rate (`fleet.series_no_rate` gegen `fleet.series_empty`). Die
Einheit `tok/s` und das Fenster (`min`, `s`) sind Einheiten der Achse und bleiben
unübersetzt.

**Der Zeiger auf der Fläche (issue #102).** Die Fläche ist 46 px hoch (34 px bis
#145); eine y-Achse wäre dort kleiner als ihre Beschriftung. Der Zeiger ersetzt
sie: er nennt **eine** Zahl — `total` des Buckets, auf den er zeigt —, und zwar
in der Kopfzeile, an der einen Legendenmarke, die ohnehin dort steht. Kein
Kasten über der Fläche (er verdeckte genau die Form, nach der man fragt), kein
neues Wort: die id der Legende ist die id des Readouts, und beim Verlassen steht
die Legende wieder da. Die Zahl steht in tabellarischen Ziffern; der Kopf ist
14 px hoch und bleibt es, also springt nichts. Das Zustandswort steht **nicht**
hier, sondern in der Zelle darüber: es ist ein Satz über die Zahl, und die
Fläche hat für einen Satz keinen Platz.

Ein 1-px-Fadenkreuz im gedämpften Vordergrundton (`--fg-3`, `non-scaling-stroke`)
zeigt die x-Position, nicht den Wert. Die Rechnung ist eine Abbildung, keine
Schätzung: der viewBox (1000 Einheiten) ist auf die Karte gestreckt, also kommen
die Pixel aus `getBoundingClientRect()` des `<svg>`, der Bucket aus dem Bruchteil
und `span` (Anzahl Buckets − 1, dieselbe Zahl, mit der der Pfad gezeichnet wird),
gerundet und auf 0…`span` geklemmt. Am Rand heißt das: der erste Pixel ist
Bucket 0, der letzte ist der letzte Bucket.

**Ein leerer Bucket ist keine Null.** Die Sondierung läuft alle 10 s in 5-s-Eimer
(#96), also ist jeder zweite Bucket planmäßig leer. Der Readout schreibt dort
`—` und nie `0` — eine 0 würde den Abtakt als Messung ausgeben. Dieselbe Regel
wie beim Pfad: `null` ist „keine Probe", nicht „null tok/s".

**Der Zustand überlebt den Patch.** Er liegt in einer Modulvariable und wird von
`sparkline()` gelesen, nicht nachträglich ins DOM gemalt: der 2-s-Patch baut die
Zeichenkette neu, und die Zeichenkette ist die Funktion dieses Zustands (dieselbe
Regel wie `showDim` und `loadHideIdle`). Ein Fadenkreuz, das nur einmal ins SVG
geschrieben wird, wäre zweimal pro Sekunde weg. Der Zeiger wird auf
Dokument-Ebene gelesen, weil ein Listener am `<svg>` nach dem ersten Patch nicht
mehr existiert; `pointerType === 'touch'` bleibt draußen — auf einem Finger gibt
es kein Hovern, und das `aria-label` nennt unverändert den letzten Wert der
Reihe.

### Modelltabelle

| Kennzahl | Definition | Quelle |
|---|---|---|
| **geladen** | Ob die Gewichte dieses Modells auf diesem Knoten resident sind. „verfügbar“ kostet nur Plattenplatz, „geladen“ Speicher. | `/healthz → models[].hosts[].loaded (oMLX /v1/models/status)` |
| **Größe geschätzt** | Erwartete Größe der Gewichte aus der Modellkonfiguration, bevor der Knoten sie geladen hat. | `/healthz → models[].hosts[].estimated_size (oMLX /v1/models/status)` |
| **Größe gemessen** | Tatsächlich belegter Speicher nach dem Laden; die Abweichung zur Schätzung ist der Kalibrierfehler. | `/healthz → models[].hosts[].actual_size (oMLX /v1/models/status)` |
| **Kontext** | Maximale Kontextlänge des Modells in Token. | `/healthz → models[].hosts[].context_len (oMLX /v1/models)` |
| **laufende Anfragen** | Anfragen für dieses Modell auf diesem Knoten, gerade jetzt. | `/healthz → models[].hosts[].inflight` |
| **Thread-Slots** | Threads dieses Modells, die auf diesem Knoten liegen. | `/healthz → models[].hosts[].threads` |
| **tok/s** | Die Dekodierrate, die für **dieses Modell auf diesem Knoten** gemessen wurde (geglättet, lastabhängig). Ohne Messung steht `—`; die kalibrierte Kapazität der Maschine steht nur im Tooltip und ist dort als Eigenschaft der Maschine benannt. | `/healthz → models[].hosts[].tg_tps`; Kapazität im Tooltip aus `/config → hosts[].tg_tps` |
| **Prefill-Preis** (PP, #288/#293/#290) | Was ein **kalter** Prefill dieses (Modell, Knoten)-Paares kostet, in tok/s — und die Herkunft als Wort, ohne Hover: `kalibriert` (eine kalte 16k-Messung aus der Prefill-Tour), `gemessen` (p90 über kalte Minuten), `gesetzt` (von Hand oder aus `config.yaml`, also konfiguriert statt effektiv). Gibt es eine gemessene Größenkurve, nennt der Tooltip stattdessen die Kurve (`models.pp_tip_curve`: linear am Prompt interpoliert, oberhalb der größten Stufe konstant). `—` steht nur, wenn es gar keinen Preis gibt; die Zeile darunter ist die **warme** Latenz bis zum ersten Token, eine Zeit und nie eine Rate. | `/healthz → threads.load_keys` (`models.<model>.pp.<host>`, `models.<model>.pp_curve.<host>`, `pp.rates.<host>`, `source`), `threads.warm_pp.<model>.<host>` |

### Das Schloss in der Modellzeile (#23, #118)

Ein Schloss je **Modell**zeile, in der Zelle mit dem `rowspan` — nie eines je
Knotenzeile. Die Sperre ist eine Aussage über das Modell („darf nicht entladen
werden", `ripple/model_policy.py:103`), nicht über einen Rechner; ein Schloss
neben dem Knotennamen würde eine Sperre je Knoten behaupten, die es nicht gibt.
`hosts[].lock` sagt nur, wo die Sperre gerade etwas schützt (gesperrt **und**
dort geladen), `models[].lock` ist der Zustand, den das Icon zeigt
(`ripple/proxy.py:3631`).

| Zustand | Farbe | Form | Was er heißt |
|---|---|---|---|
| offen | `--fg-2` | Bügel endet oben | nicht gesperrt: RIPPLE darf das Modell verdrängen. Der ungeschützte Zustand ist kein Erfolg — deshalb kein `--ok` |
| geschlossen | `--down`, Modellname in `--load` | Bügel sitzt am Körper | gesperrt; der Tooltip nennt die Knoten, die es halten, oder dass die Sperre nichts verweigert |
| geschlossen, **nirgends machbar** (#126) | `--down`, Modellname in `--load`, Kontur **gestrichelt** | Bügel am Körper, `!` im Körper, Körper schraffiert | gesperrt, aber zurzeit nirgends resident machbar: die Sperre ist gespeichert, kein Knoten könnte das Modell halten. Der Tooltip nennt Knoten und Grund mit den Zahlen (`lock.warn_tip`) |
| geschlossen, ohne Admin-Schlüssel | `--down`, `opacity: .55` | wie geschlossen | sichtbar, aber nicht bedienbar: `aria-disabled`, der Tooltip sagt warum |
| geschlossen, Builtin | `--down`, `opacity: .55` | wie geschlossen | MarkItDown: immer gesperrt, nie aufhebbar, eigenes Tooltip, kein Policy-Feld |

Die Farben stehen in `ripple/static/dashboard.css:558` (offen `--fg-2`) und `:560`
(geschlossen `--down`); der Modellname folgt mit `:564`. Offen und geschlossen
unterscheiden sich in der **Form des Bügels**, nicht nur im Ton
(`ripple/static/dashboard.js:3369`) — bei 26 px ist die Form die primäre
Information, die Farbe verstärkt sie. Der Zustand hängt an `data-locked`, damit
der 2-s-Patch Attribut und Pfad umschreiben kann, ohne den Knoten zu ersetzen.

**Der dritte Zustand: gespeichert, aber nirgends machbar (#126).** Zwischen offen
und geschlossen liegt er nicht — das Schloss ist **geschlossen**, die Sperre ist
gesetzt und gespeichert; sie kann nur gerade nirgends eingelöst werden. Unterschieden
wird er nicht im Ton, sondern in der **Kontur**: gestrichelt statt durchgezogen,
dazu ein `!` im Körper und eine Schraffur — das bleibt auch in Graustufen und für
ein Auge, das `--down` von `--fg-2` nicht trennt. `aria-label` und Tooltip sagen
dasselbe in Worten: `lock.warn` als Zustandswort über `lock.aria` („Sperre für
{model}: gesperrt, nirgends resident machbar"), der Grund in `lock.warn_tip` mit
`{host}` und `{reason}`. Die Zahlen stehen im Tooltip, nicht am Icon — 26 px
tragen keine GB-Angabe. Geschrieben wird wie jeder Lock: die Antwort sagt
„gespeichert, aber …" (`lock.warn_saved`), keine 409, und nichts wird automatisch
verdrängt, entsperrt oder neu gepinnt.

**Eine Rechnung, nicht zwei.** `feasible` je Modell und `fits`/`fit_reason` je Host
in `GET /admin/models` kommen aus derselben Prognose, mit der der Preload
entscheidet, ob ein gesperrtes Modell Platz findet. Die Seite rechnet nichts nach:
sie malt den dritten Zustand aus dem Feld und zitiert den Grund. Eine zweite
Rechnung im Browser wäre die Stelle, an der das Schloss „machbar" sagt und der
Preload zwei Sekunden später „does not fit" meldet.

**Die Ausnahme: ein oMLX-Builtin (#118).** MarkItDown ist kein Modell, sondern
eine virtuelle Engine (`engine_type: markitdown`, `ripple/backends.py:57`): ohne
Gewichte resident, an das nichts geroutet wird, in keiner Allow-List. Sein
Schloss ist **immer** geschlossen und **nicht** aufhebbar — es ist abgeleitet,
nicht gespeichert (`ripple/proxy.py:986`). Deshalb ist es abgeschaltet
(`aria-disabled`), trägt ein eigenes Tooltip und hat in seiner Zeile **kein**
Policy-Auswahlfeld: eine Auswahl würde eine Entscheidung anbieten, die es nicht
gibt. Ein Klick schreibt nichts; die Admin-Routen antworten `409 lock_builtin`.

**Das Schloss wandert nie in die Knotenzelle.** Es gibt genau ein Icon je Modell,
und es sitzt in der Zelle, die die Zeilen des Modells zusammenfasst
(`ripple/static/dashboard.js:1553`). Eine Sperre je Knoten wäre eine andere,
gröbere Aussage — sie würde behaupten, ein Modell sei auf einem Knoten geschützt
und auf einem anderen verdrängbar, was der Zustand nicht hergibt.

**Was das Icon nicht sagt.** Ein geschlossenes Schloss bei einem kalten Modell ist
`locked, not resident`: die Zusage steht, es ist nur nichts da, was sie schützt.
Der Tooltip sagt das (`lock.nowhere`), und das Icon bleibt geschlossen, weil die
Sperre gesetzt ist. Zwei Aussagen in einem Zeichen: das Schloss ist der Eintrag,
der Tooltip seine Wirkung. Ein geschlossenes Schloss bei einem Modell, das kein
Knoten routet, sieht genauso aus — dort ist die Wirkung ebenfalls null, der Satz
im Tooltip nennt aber den falschen Grund (er sagt „nicht geladen", obwohl das
Modell geladen ist). Das ist ein Satz in der Seite, nicht im Entwurf; die
Kombinationen stehen in `docs/model-policy.md`, *The combinations*.

### Verteilung

| Kennzahl | Definition | Quelle |
|---|---|---|
| **Zielanteil** | Soll-Anteil in der Währung des Blocks: für ein Decode-Modell der gemessene Decode-Anteil (`decode share`, aus `models[].hosts[].target_share`, Tafel `threads.target_share_tg`, Rückfall `threads.target_share`); für ein Embedding-/Rerank-Modell der Gewichtsquotient (`node weight`, `threads.target_share`) — einen Prefill-Zielanteil gibt es im Verteilungsblock nicht (#287). | `/healthz → models[].hosts[].target_share, threads.target_share_tg, threads.target_share` |
| **Ist-Anteil** | Tatsächlicher Anteil **dieses Modells** an seinen eigenen gebundenen Thread-Slots, gerade jetzt — roh gezählt, wie die Zeile `N von M Slots` daneben. Die Spaltenüberschrift heißt `Thread-Anteil` (#91), weil der Wert Threads zählt und nicht Requests; seit #238 ist der Bezug das Modell, nicht die Flotte. | `/healthz → threads.model_share[<model>][<host>]` |
| **Abweichung** | Ist minus Ziel in Prozentpunkten. | `berechnet aus threads.model_share − Zielanteil (models[].hosts[].target_share bzw. threads.target_share)` |
| **Flottenzeile** | Einmal über den Blöcken: alle gebundenen Slots der Flotte, ihr Ist- und ihr Ziel-Anteil je Knoten — die Zahl, die vorher in jedem Block stand. | `/healthz → threads.actual_share, threads.active, hosts[].max_threads` |
| **Requests im Fenster** | Anfragen, die RIPPLE in diesem Fenster für dieses Modell an diesen Knoten geschickt hat — die zweite, ehrliche Zahl neben dem Slot-Anteil. Sie bleibt sichtbar, wenn kein Thread gebunden ist. | `/healthz → hosts[].requests_by_model`, `requests_window_seconds` |
| **Arbeitsanteil** | Anteil an den Token, die die Knoten für dieses Embedding- oder Rerank-Modell im Fenster gemeldet haben (`usage.total_tokens` je Knoten und Modell aufsummiert); nur wenn `dashboard.utility_share: work` gesetzt ist, sonst Anfrageanteil. Die Spaltenüberschrift heißt `Work share`, die Note darunter nennt die Einheit (`12 480 tokens`). | `/healthz → hosts[].work_by_model`, `work_by_model`, `requests_window_seconds` |
| **keine Arbeitsdaten im Fenster** | Steht bei `utility_share: work`, wenn die Knoten im Fenster keine Token für dieses Modell gemeldet haben: der Block fällt auf den Anfrageanteil zurück und sagt es. | `berechnet aus hosts[].work_by_model, hosts[].requests_by_model` |
| **kein warmer Thread** | Steht in der Balkenspalte, solange das Modell keinen einzigen Thread hält: der Balken misst den Anteil an den belegten Slots, und ohne einen gibt es nichts zu füllen. Die Zeile bleibt trotzdem, mit ihrer Request-Zahl (#91). | `/healthz → models[].hosts[].threads` |
| **Slots belegt** | Thread-Slots, die dieses Modell gerade belegt, gegen die Slots, die seine Knoten zusammen führen dürfen (max_threads je Knoten). | `/healthz → threads.registry, hosts[].max_threads` |
### Entscheidungsstrom

| Kennzahl | Definition | Quelle |
|---|---|---|
| **Momentaufnahme** | Zeitpunkt, zu dem dieser Abzug von /healthz und /stats genommen wurde. Die Seite selbst verbindet sich nicht. | `Abzug von /healthz + /stats, 15.11.2026` |
| **Zeit** | Zeitpunkt der Entscheidung, Ortszeit des Rechners, auf dem RIPPLE läuft. | `/stats → decisions[].time` |
| **Modell** | Angefragtes Modell. | `/stats → decisions[].model` |
| **Knoten** | Knoten, an den die Anfrage ging. | `/stats → decisions[].host` |
| **Grund** | Warum dieser Knoten — die Erklärung steht am Chip. | `/stats → decisions[].reason` |
| **Prompt-Größe** | Zeichen im Prompt der Anfrage; bestimmt den Prefill-Aufwand. | `/stats → decisions[].prompt_chars` |
| **Dauer** | Zeit von der Annahme bis zur letzten Antwortzeile, in Millisekunden. | `/stats → decisions[].duration_ms` |
| **Status** | HTTP-Status, den der Client bekommen hat. | `/stats → decisions[].status` |
| **Dauerbalken** | Länge relativ zur längsten Entscheidung im Puffer — zeigt Ausreißer, nicht Absolutwerte. | `berechnet aus decisions[].duration_ms` |
| **Einträge** | Wie viele Entscheidungen der Ringpuffer gerade hält (höchstens 50). | `/stats → decisions[]` |
| **Median / p90** | Median und 90-Prozent-Wert der Dauer über alle Einträge im Puffer. | `berechnet aus /stats → decisions[].duration_ms` |
### Thread-Registry

| Kennzahl | Definition | Quelle |
|---|---|---|
| **Schlüssel** | Der Client-Schlüssel, der diesen Thread geöffnet hat; `ohne Schlüssel` heißt, die Anfrage kam ohne Schlüssel an (Loopback). Der Name bleibt beim Öffner, auch wenn ein anderer Schlüssel den Thread per Prefix-Match übernimmt. | `/healthz → threads.registry[].key_name` |
| **Züge** | Anfragen, die dieser Thread seit seinem Anlegen geführt hat. | `/healthz → threads.registry[].turns` |
| **idle** | Alter der letzten Anfrage dieses Threads — **in seiner Einheit** (`vor 2 min`, `vor 1 T.`), nicht in Sekunden: `86 400 s` war in sieben der sechzehn Kataloge breiter als die Zeile (#93). | `/healthz → threads.registry[].idle_seconds` |
| **still** | Der Thread hat länger als `THREAD_SILENT_SECONDS` (900 s) keine Anfrage mehr bekommen. Das Abzeichen steht nur dann; der Tooltip nennt die Schwelle. Siehe unten. | `berechnet aus threads.registry[].idle_seconds, .active` |
| **TTL** | Nach dieser Zeit ohne Anfrage wird der Thread verworfen und gibt seinen Slot frei. Die Zeile zeigt seit #34 nicht mehr die feste Zahl, sondern die Restzeit („27 min"), bei null „frei"; die eingestellte TTL steht im Tooltip. | `/healthz → threads.registry[].ttl_seconds − idle_seconds (server_time)` |
| **Anfrage läuft** | Anfragen, die gerade auf diesem Thread laufen. Solange eine läuft, hält der Thread seinen Slot, und der Löschknopf ist aus — der Endpunkt antwortet dann 409. | `/healthz → threads.registry[].active` |

**Der stille Thread (#93).** Ein Thread, der nie wieder eine Anfrage bekommt,
hält seinen Slot trotzdem bis zum TTL — und die Thread-Zahl wird als „was läuft"
gelesen. Am 19.11. auf der laufenden Instanz gemessen: drei Threads, zwei an
`alpha` gebunden, aber nur eine Aufgabe lief dort. Der zweite stand auf
`turns=23`, `active=0`, `idle_seconds=1394` und bekam nie wieder etwas — der
Cache-Scope desselben Gesprächs, bevor die Session-Id des Clients wechselte. Ist
die Id einmal weitergezogen, kann dieser Thread nie wieder aufgenommen werden;
er ist von einem lebenden, nur gerade ruhenden Thread nicht zu unterscheiden.

Die Seite zeigt die Stille deshalb **in der Zeile** (Option 1 des Issues), ohne
neuen Backend-Schlüssel und ohne Änderung an `ripple/registry.py` oder am
TTL-Verhalten: `/healthz → threads.registry[]` trägt `idle_seconds`, `turns` und
`active` längst.

- **Schwelle.** `THREAD_SILENT_SECONDS = 900` in `dashboard.js`, eine benannte
  Konstante mit Begründung im Kommentar: 900 s ist das Thread-Decay-Fenster der
  Platzierung (`placement.thread_decay_seconds`) — der Punkt, ab dem die
  Platzierung den Thread selbst nicht mehr als warm zählt — und die Hälfte der
  voreingestellten `affinity.ttl_seconds` (1800 s). Ein Thread, der eine Viertel-
  stunde nichts bekommen hat, wird in der Praxis nicht wieder aufgenommen.
- **Zeichen.** Ein Chip mit dem Wort (`still`) und ein Attribut
  (`data-silent="true"`), keine bloße Abwesenheit von `active`: `active: 0`
  beschreibt auch einen Thread, der vor einer Sekunde geantwortet hat. Die Farbe
  (`--warn`) verstärkt das Wort, sie trägt es nicht allein; der Tooltip nennt die
  Schwelle in Minuten. Das Attribut fehlt bei einem gesunden Thread — ein
  `false` wäre eine zweite Wahrheit, die im Takt mitgepflegt werden müsste.
- **Alter in seiner Einheit.** Die Zeile zeigt `vor 2 min` / `vor 1 T.` aus den
  Ids `fleet.ago_s|ago_min|ago_h|ago_d` (Grenzen 60/60/24), nicht die rohen
  Sekunden. Der alte Id `threads.idle` interpolierte `{n} s`; er nimmt jetzt das
  fertige Alter (`{t}`), damit die Falle nicht in einem zweiten Katalog
  weiterlebt.

**Die Aufteilung steht im Tooltip, nicht in der Zelle.** Die Karte eines Knotens
zeigt in der Zelle weiter **eine** Angabe — belegte Slots / maximale Slots. Wie
sich die Slots aufteilen (`1 arbeitend · 2 ruhend · davon 1 still`), steht im Tooltip:
eine zweite Zahl in einer 150-px-Zelle bricht das Layout in der Hälfte der
Sprachen. Dieselbe Regel wie überall auf der Seite — eine Angabe in der Zelle,
die Aufschlüsselung im Tip.

**Der Löschknopf (#35).** Ein Thread hält den Slot seines Knotens bis zum TTL
(1800 s) nach seiner letzten Anfrage; die Seite konnte das bisher nur abwarten.
Jeder Eintrag trägt deshalb einen Knopf `löschen`, der den Thread verwirft und
den Slot damit sofort freigibt — `DELETE /admin/threads/{key}`, hinter
demselben Admin-Schlüssel wie jeder andere Schreibgriff der Seite. Der Schlüssel
im Pfad ist das `label`, das die Seite zeigt (die ersten 24 Zeichen, bei
Sitzungs-Ids `sid:…`); RIPPLE löst ihn **gegen die Registry** auf, statt ihn neu
abzuleiten — ein langer `sid:`-Schlüssel kommt hier abgeschnitten an, und nur die
Registry kennt den ganzen. Eine Rückfrage vor dem Aufruf; ein Abbruch schickt
nichts, und nach dem Erfolg läuft derselbe Tick wie nach jeder anderen
Admin-Aktion, ohne Neuladen der Seite. Läuft noch eine Anfrage auf dem Thread,
ist der Knopf aus und sagt warum (`Anfrage läuft`): den Slot unter einer
laufenden Anfrage wegzuziehen ist genau das, was die Reservierung verhindert.
Der Preis steht im Tooltip — der Prefix-Cache ist nicht wiederherstellbar, die
nächste Anfrage zahlt den Prefill.

### Last (Knoten, API, Modelle) (2.1, #33, #208, #240, #265)

Die Sektion heißt seit #240 nach allen drei Tabellen, die sie rendert: der Balken
und die Arbeitstabelle je **Knoten**, die Tabelle je **API-Schlüssel** (#208) und
die Tabelle je **Modell** (#240). Vorher hieß sie `Load per host` — das war der
Name der ersten Tabelle, und die zweite stand damit unter einer Überschrift, die
sie nicht nannte. Jede der drei Tabellen trägt jetzt ihre eigene Unterzeile
(`load.by_host`, `load.by_token`, `load.by_model`); keine ist mehr der Titel der
Sektion. Unter ihnen steht seit #265 der vierte Block, die Zähler der Flotte
(`load.by_fleet`) — die Flotte ist keine Dimension und deshalb keine vierte
Spalte der drei, sondern ein eigener Block.

Ein Balken je Knoten (die fünf Zustände als Segmente), darunter die Legende,
dann die Arbeitstabelle, darunter die Gegenprobe. Die Zeit ist **exklusiv**:
jeder Probe-Takt (10 s) wird genau einem der fünf Zustände zugeordnet, also
addieren sie sich auf das abgetastete Fenster — die Segmentbreite ist der Anteil
daran. `Lädt` ist ein eigener Zustand, weil ein 453-GB-Kaltstart rund zwei
Minuten dauert und weder Leerlauf noch Decode ist.

Farben: Leerlauf neutralgrau, **Lädt blau**, **Prefill orange**, Decode grün,
Gemischt violett. Laden und Prefill sind beide „der Knoten arbeitet, liefert
aber noch nichts" — zwei Blautöne nebeneinander waren im Balken nicht zu
unterscheiden, deshalb trägt Prefill den Warn-Ton (issue #39).

**Leerlauf ausblenden** (issue #39): Ein Umschalter über den Balken nimmt den
Leerlauf aus der Rechnung, die Prozente beziehen sich dann auf die Zeit unter
Last (Fenster minus Leerlauf) — man sieht die Aufteilung der *Arbeit* statt des
Anteils Arbeit am Tag. Reine Ansicht, kein Serverzustand; eine Zeile ohne Last
sagt das („keine Last") statt einen leeren Balken zu zeigen, der von fehlenden
Daten nicht zu unterscheiden wäre.

**Die Summenzeile ist die lauteste Zeile (issue #102).** Sie war es nicht: der
Name stand in `--fg-2`, der Balken trug `opacity:.7`. Die Summe war also leiser
gezeichnet als ihre Teile, und weil die Deckkraft am Container hing, wurde auch
die leere Spur mitgeblasst — die gepunktete Fläche, die „hier war nichts" sagt,
sah aus wie „hier war wenig". Beides ist ersetzt. Der Name liest in `--fg` wie
jeder andere Name; die fünf Segmentfarben bleiben unverändert.

**Summenzeilen werden durch eine Achse getrennt, nicht durch einen Rahmen
(issue #106).** #102 hatte die Summe mit einem 1-px-Ring in `--fg-2` (`outline`,
`outline-offset:1px`) um den Balken hervorgehoben. Der Ring war #a8b2c0
(Luminanz 0,440), der idle-Anteil des Balkens #7b8694 (0,234): 45
Luminanzstufen Unterschied, aber beide **unbunt** — und ein dünner grauer Strich
um eine Fläche, die zu 70–80 % aus demselben Grau besteht, trennt sich nicht,
das Auge gruppiert ihn mit der Fläche. Ein weiteres Neutral hätte dasselbe
Problem nur verschoben. Statt dessen eine **Achse**: die Summenzeile steht
8 px tiefer als ihre Teile, und über ihr läuft eine 1-px-Linie in `--line-3`
(#46505e) über die volle Zeilenbreite. Eine Linie über einer Summenzeile ist die
Buchhaltungskonvention, und sie kann mit keiner Segmentfarbe verwechselt werden:
ihre Luminanz (0,079) liegt unter der jedes Segments (das dunkelste, idle, ist
0,234 — die Linie ist dreimal dunkler), gegen die Segmente sind es 2,2–3,8 : 1
(idle 2,2, decode 2,7, gemischt 3,1, lädt 3,2, prefill 3,8), gegen das Panel
2,2 : 1. Sie ist damit sichtbar, aber leise — sie trennt, sie ruft nicht.

Die Linie ist ein eigenes Element (`#load .load-sum-rule`) im Markup der
Summenzeile, kein `border-top`: ein Border würde die Zeile um 1 px verschieben.
Sie steht absolut (`position:absolute; left:0; right:0`) gegen die Zeile und
sitzt damit **im** Abstand — ein `grid-column:1/-1`-Kind würde eine zweite
Rasterreihe samt `gap` aufmachen und die Zeile um 15 px wachsen lassen. Der
Abstand (8 px `margin-top`) wird aus dem unteren Padding des Blocks bezahlt
(12 px − 8 px), damit die Höhe von `#load` gleich bleibt — bei 1440 px
(287 px) und bei 741 px (422,56 px) vor und nach der Änderung gemessen, nicht
geschätzt.

**Die Summenzeile ist eine Stufe heller, nicht höher (issue #142).** #138 hatte die
Summe über die Höhe markiert: der Balken 14 → 21 px, 50 % höher als der seiner
Teile. Die Betreiberprüfung am 21.11.2026 hat das zurückgenommen, aus zwei
messbaren Gründen: der 21-px-Balken ist das einzige hohe Element in `#load`, also
landet der Blick zuerst auf der Summe statt auf den Knoten; und die Achse saß 8 px
über dem Balken, aber 12 px unter der Zeile darüber — sie klebte an der Summe,
statt zwischen den Zeilen zu schneiden. Sie steht jetzt auf `top:-10px`, also 9 px
über der Summe und 11 px unter der Zeile darüber.

Drei Rahmenbreiten wurden auf der laufenden Seite gerendert und verworfen: 1 px in
`--fg` ist neben dem Leerlauf-Grau nicht zu sehen, 2 px liest sich als
konkurrierender Rahmen, 3 px in `#fff` lassen von 14 px Balkenhöhe nur 8 px Farbe
(57 %) und sind der hellste Wert der Palette — der Rahmen ruft lauter als die
Summe. Wer einen Innenring baut: `box-shadow: inset` ist hier wirkungslos, die
Segmente sind Kinder mit `height:100%` und decken ihn zu; nur `outline` mit
negativem `outline-offset` malt über den Inhalt.

Was bleibt, ist eine **Helligkeitsstufe**: dieselben fünf Farbtöne, eine
Wahrnehmungsstufe heller bei gleichem Farbton (CIE Lab, `--sum-idle` …
`--sum-mixed`). HSL-Lichtigkeit +8 % war der erste Versuch und ist nicht
gleichmäßig — gemessen +4,9 (prefill) bis +9,0 (decode, gemischt) —, die Zeile
wirkte damit ungleichmäßig aufgehellt statt eine Stufe heller. Ziel sind +9 L\* bei
gleichem a\*/b\*; vier Farben treffen das auf eine Nachkommastelle, das Orange
(`--warn`) sitzt am Rand von sRGB und kommt mit `#ffbb55` (ΔE76 2,1 zur idealen
Farbe) auf +8,4. +6 L\* war im Vergleich zu subtil; +9 ist die Obergrenze, darüber
kippt das Leerlauf-Grau auf `--fg-2` und die Summe sähe aus wie eine fremde
Farbfamilie. Die Legende zeigt weiter die Grundfarben der Knoten — sie beschreibt
die Teile, nicht die Summe.

| Kennzahl | Definition | Quelle |
|---|---|---|
| **Leerlauf** | Exklusive Zeit ohne jede Anfrage auf diesem Knoten. | `/healthz → load.hosts[].idle` (oMLX `/admin/api/activity`, ein Takt je 10 s) |
| **Lädt** | Exklusive Zeit, in der ein Modell geladen wurde (`is_loading`). | `/healthz → load.hosts[].loading` |
| **Prefill** | Exklusive Zeit mit einer Anfrage zwischen Auslieferung und erstem Token. | `/healthz → load.hosts[].prefill` (`prefilling`) |
| **Decode** | Exklusive Zeit, in der Token erzeugt wurden. | `/healthz → load.hosts[].decode` (`generating`) |
| **Gemischt** | Takte, in denen der Knoten gleichzeitig prefilled und generiert hat. | `/healthz → load.hosts[].mixed` |
| **Anfragen** | Vom Knoten beantwortete Anfragen seit Beginn des Zählers; ein gescheiterter Verbindungsversuch ist ein Fehler und keine Anfrage. | `/stats → host_stats.hosts[].requests` |
| **Prefill s / Decode s** | Summe von `usage.prompt_eval_duration` / `usage.generation_duration` — von oMLX selbst gemessen, hier nur addiert. Keine eigene Spalte mehr: der Balken zeigt sie als Anteil, der Tooltip als Dauer. | `/healthz → load.hosts[].prefill_seconds, generation_seconds` |
| **Client s** | RIPPLEs eigene Uhr von der Auslieferung bis zum letzten Byte: was der Client gewartet hat. Steht **neben** den Knotenzeiten, nicht an ihrer Stelle — Warteschlange und Netz sind darin. Nicht in der Tabelle: es ist eine Diagnose, kein Zustand. | `/healthz → load.hosts[].client_seconds` |
| **Prompt-/Completion-Tokens** | Summe aus dem `usage` der Antworten, angezeigt in **Mtok** (zwei Stellen, `<0,01` unterhalb der Anzeigegrenze). | `/healthz → load.hosts[].prompt_tokens, completion_tokens` |
| **ohne Aufteilung** | Anfragen ohne `usage`-Objekt (Client-Abbruch, Fehler, ein Backend, das nicht misst). Tokens sind vielleicht gezählt, die Aufteilung ist unbekannt und wird **nicht** geschätzt. | `/healthz → load.total.requests_without_usage` |
| **seit** | Beginn des Fensters (letzter Reset oder Prozessstart) und seine Länge. Seit #259 ist die Länge der gewählte Zeitraum. | `/healthz → load.since, load.window_seconds` |
| **Zeitraum** | Die Spanne, für die alle drei Tabellen antworten: `15 min`, `24 h`, `7 d`, `30 d` oder `seit Reset` (Vorgabe). `data_since` ist der früheste Zeitpunkt, für den ein Bucket antworten kann — liegt er nach dem Beginn der Spanne, sagt die Unterzeile „Daten seit …". | `/healthz → load.period, load.data_since` |
| **Gegenprobe** | Die eigene Zählung der Knoten aus ihrer SQLite (`range=today`), neben RIPPLEs Buch und nie darin. Die Lücke zwischen beiden ist der Verkehr, der an RIPPLE vorbei ging. | `GET /admin/api/usage?range=today` je Knoten → `totals` |
| **Zurücksetzen** | Setzt die Zählung auf null und zählt ab jetzt neu — **alle** Zahlen des Blocks: das Ledger und die Fensterreihen (`requests_by_model`, `tokens_by_model`, `work_by_model`), also auch die Tabelle je Modell und den Anfrageanteil der Verteilung. Die abgetastete Reihe (`hosts[].series`, die 15-Minuten-Kurve und die Rate) bleibt: sie misst, was die Knoten taten, sie zählt nicht, was geschah. Die Datei auf der Platte hält die Nullen, bevor die Antwort kommt. Braucht den Admin-Schlüssel; die Rückfrage nennt vorher Anfragen, Prompt- und Completion-Tokens, die Spanne und ihren Beginn, und dass die Buckets hinter `15 min`, `24 h`, `7 Tagen` und `30 Tagen` mitgehen (#270). | `POST /admin/stats/reset` |

#### Der vierte Block: die Zähler der Flotte (#265)

Acht Zahlen in einem Band aus acht Kacheln, unter den drei Tabellen und über
der Fußzeile des Blocks. Sie standen bis #265 als Streifen am Ende von §1 und
lasen `/stats`: die Zähler des Prozesses, ohne Zeitraum, neben Karten, deren
Zahlen für ein Fenster gelten — und zwei ihrer Unterzeilen sagten „seit dem
Start". Ein Leser, der den Streifen unter einem Block mit Zeitraum-Umschalter
sieht, liest ihn als dessen Zahlen; das war die falsche Aussage, nicht die
falsche Zahl.

**Warum acht Kacheln und keine neunspaltige Tabelle.** Der erste Entwurf war
eine vierte Tabelle mit einer Namensspalte (`Flotte`) und acht Zahlenspalten —
dieselbe Bauform wie die drei darüber. Gemessen trägt sie nicht: bei 1440 px
sind das 1327 px für neun Zellen, also 154 px je Zahl. Die längste
**unbrechbare** Überschrift der sechzehn Kataloge ist das russische
`Перепривязка` mit 147 px im Kopfzeilen-Font (12 px, versal, 0,03 em Sperrung);
mit der Zellpolsterung von 2 × 6 px braucht sie 159 px. Acht Spalten bräuchten
also 96 + 8 × 159 = 1368 px — 41 px mehr, als die Seite bei 1440 hergibt. Die
Kopfzelle liefe in die Nachbarspalte (die Klasse Fehler von #53, dort an
`COMPLETION-TOKENS` und `Κατάσταση` gemessen) oder die Tabelle bekäme bei 1440
einen waagerechten Balken; ein `min-width` von 720 px, das nur die englischen
Wörter trägt, lässt „Verdrängt" schon bei 741 px um 7 px überlaufen.

Eine Kachel trägt ihr Label **über** der Zahl und darf umbrechen;
`repeat(auto-fit,minmax(280px,1fr))` gibt ihr bei 1440 px 332 px (vier je
Reihe), bei 900 px zwei, auf dem Telefon eine. In jeder der sechzehn Sprachen
bleibt das Label in seiner Kachel, und der Block braucht keinen eigenen
Scroller. Es ist außerdem die Form, die der Streifen schon hatte (Label oben,
Zahl darunter): die Lesegewohnheit zieht mit, nur der Zeitraum ist neu. Die
Typografie bleibt die des Blocks — Label wie ein `th-main` (12 px, versal,
gesperrt, `--fg-2`), Zahl in `--t-l`, rechtsbündig und tabellarisch.

Warum überhaupt ein eigener Block und keine Spalte in einer der drei Tabellen:
die drei **vergleichen Zeilen** (Knoten, Schlüssel, Modelle). Die Flotte ist
keine Dimension — es gibt genau eine, und ihre sechs übrigen Zähler haben keine
Zeile darüber, in die sie gehörten.

**Warum zeitraumgebunden.** `load.fleet` antwortet für denselben Zeitraum wie
`load.total` — der Umschalter von 2.1 gilt für alle vier, ohne zweiten Griff.
`requests` und `errors` werden dabei **nicht neu gezählt**: der Server kopiert
sie aus `load.total`, damit die Zeile und die Summenzeile derselben Seite nicht
zwei Zahlen für eine Sache zeigen. Die sechs übrigen (`http_503`, `http_507`,
`thread_hits`, `threads_new`, `threads_evicted`, `threads_rebind`) liest ein
Sampler je Probe-Takt aus `Stats` und schreibt die Differenz in den Bucket des
Takts; der Block summiert dieselben Buckets wie die drei Tabellen.

**Warum die Laufzeit draußen bleibt.** `uptime_seconds` ist die Laufzeit des
Prozesses, nicht des Fensters: ein Ledger-Reset verschiebt das Fenster und lässt
die Laufzeit stehen. Sie steht in der Fußzeile (`up N min`) und wäre in diesem
Block die einzige Zahl, die die Frage des Blocks nicht beantwortet. Der Streifen
hatte sie, weil er keine Frage hatte.

**Warum acht Kacheln und nicht sieben.** Der Streifen bündelte `503 / 507` in
einer Zelle (`6 / 1`) und `neu` mit `verdrängt` als Unterzeile (`47`, darunter
`3 verdrängt`). Hier ist jedes Feld aus `load.fleet` eine Kachel: acht Zahlen,
acht Labels, acht Tips. Zwei Kacheln teilen sich einen Tip, weil ein Satz zwei
Zahlen definiert — `503` und `507` (`tip.k_5xx`), `neu` und `verdrängt`
(`tip.k_new`); die Definition nennt beide, die Kachel zeigt eine.

**Warum „davon" und nicht „503-Absagen".** Der Proxy zählt jede Antwort mit
Status >= 400 in `errors_total` — die 503 und die 507 eingeschlossen. Die beiden
Absagen sind also ein **Teil** von Fehler, keine dritte Summe daneben; `errors`
ist immer mindestens `http_503 + http_507`. Drei Kacheln nebeneinander
(`Fehler`, `503`, `507`) lesen sich wie eine Addition, deshalb sagen die Labels
seit #271 **davon 503** und **davon 507**, und `tip.fleet_errors` sagt es noch
einmal in einem Satz. Gezählt wird unverändert dasselbe; die Verschachtelung
steht nur da, wo sie vorher fehlte.

| Kennzahl | Definition | Quelle |
|---|---|---|
| **Anfragen** | Die Anfragen, die die Knoten im gewählten Zeitraum beantwortet haben, über die Flotte summiert — dieselbe Zahl wie die Summenzeile der Knotentabelle. | `/healthz → load.fleet.requests` (aus `load.total.requests` kopiert) |
| **Fehler** | Die Antworten des Zeitraums, die als Fehler zurückkamen — **einschließlich** der 503 und 507 darunter. | `/healthz → load.fleet.errors` (aus `load.total.errors` kopiert) |
| **davon 503** | Eine Absage mit 503, **innerhalb** von Fehler gezählt: kein gesunder Knoten bietet das Modell, der Knoten antwortete `no_slot`, ein gesperrtes Modell wäre verdrängt worden, oder die Modellliste eines Knotens war nicht lesbar. Die Zahl sagt nicht, welche der vier. | `/healthz → load.fleet.http_503` |
| **davon 507** | Ein Knoten verweigerte das Laden aus Speichergründen — ebenfalls innerhalb von Fehler gezählt. | `/healthz → load.fleet.http_507` |
| **Thread-Treffer** | Anfragen, die einen bestehenden Thread fanden. Ob dessen Prefix-Cache noch warm war, sagt der Zähler nicht. | `/healthz → load.fleet.thread_hits` |
| **Threads neu** | Neu angelegte Threads im Zeitraum. | `/healthz → load.fleet.threads_new` |
| **Verdrängt** | Threads, die für einen neuen Platz machen mussten. | `/healthz → load.fleet.threads_evicted` |
| **Rebind** | Threads, die auf einen anderen Knoten umgehängt wurden — der Sweep für die Balance und die ankommende Anfrage, die sich selbst umhängt. Ein Zähler, zwei Ereignisse; der Grund im Verlauf unterscheidet sie. | `/healthz → load.fleet.threads_rebind` |

### Last je API-Token (2.2, issue #208)

Der Balken bleibt beim Knoten. Ein Knoten ist im Leerlauf, lädt, prefilled oder
decodiert — das sind Zustände **eines Knotens über die Zeit**, und es gibt keine
ehrliche Zuordnung davon zu einem Aufrufer: ein Knoten lädt ein 453-GB-Modell,
weil es zuerst jemand braucht, und diese zwei Minuten gehören keinem Token. Was
einem Aufrufer gehört, sind die Zähler — jeder davon wird an einer Antwort
gemessen, und eine Antwort hat einen Autor. Deshalb steht unter der
Arbeitstabelle von 2.1 eine zweite Tabelle je Client-Key, und **kein** zweiter
Balken. Das ist die Betreiberentscheidung, nicht eine Auslassung.

**Dieselben drei Spalten, eine Definition.** Die Tabelle zeigt Anfragen,
Prompt-Tokens und Completion-Tokens, und sie definiert sie nicht neu: `RQ`,
`PTK` und `CTK` bedeuten hier dasselbe wie darüber, das Fenster ist dasselbe
(`load.since`, `load.window_seconds`), und `Reset` ist derselbe Knopf — er nullt
beide Tabellen und schreibt die Datei auf die Platte, bevor die Antwort kommt.
Zwei Tabellen mit zwei Definitionen derselben Spalte wären zwei Zahlen, die man
gegeneinander liest.

**Die Zeile „ohne Key".** Loopback-Anfragen kommen ohne Key an: kein Name, kein
Token. Ohne diese Zeile wäre die Summe der Key-Zeilen leise kleiner als die
Summe der Host-Zeilen, und nirgends stünde, warum. Sie heißt in der Seite „ohne
Key" (`load.no_key`) und steht an ihrem sortierten Platz, nicht am Ende — sie
ist eine Zeile wie jede andere, nur ohne Key.

**Kumulativ, und bei null beginnend.** Die Zahlen laufen seit dem letzten Reset,
wie in 2.1. Nachgefüllt wird nichts: weder das Buch auf der Platte
(`~/.ripple/host_stats.json`) noch die Zeile im Anfrage-Log hat je einen Key
getragen, und oMLX selbst sieht nur einen Flotten-Schlüssel. Jede
Rekonstruktion wäre eine Schätzung, und geschätzte Zahlen stehen in diesem
Dashboard nicht. Der alte `Stats.by_key`-Zähler bleibt, wo er ist: im RAM,
verloren beim Neustart, vom Reset nicht erfasst und voller `/v1/models`-Abfragen
— er ist nicht dieselbe Zahl wie `requests_total` (gemessen: 4376 gegen 4118 bei
27 h Laufzeit).

**Was prüfbar ist.** Die Summe der Key-Zeilen ist die Summe der Host-Zeilen —
`sum(keys[].requests) == total.requests` —, solange die Flotte im Fenster nicht
gewechselt hat: jede beantwortete Anfrage wird genau einmal gezählt. Ein Test
hält das fest.

### Last je Modell (2.1, issue #240, Ledger seit #259)

Die dritte Tabelle derselben Sektion, in derselben Bauform: Unterzeile, Kopf,
Zeilen, Summenzeile mit `group-start`, dieselbe Leerzeile — ohne Daten keine
Tabelle und keine Unterzeile. Sie beantwortet die Frage, die weder die Knoten-
noch die Schlüsseltabelle beantwortet: **welches Modell trägt die Last.**

**Eine Spanne für alle drei (issue #259).** Bis #259 antwortete die Tabelle für
einen anderen Zeitraum als die zwei über ihr: sie summierte
`hosts[].requests_by_model` und `hosts[].tokens_by_model` über die 900-s-Serie,
während Knoten- und Schlüsseltabelle das Ledger seit dem letzten Reset zeigten —
drei Tabellen, zwei Spannen, und `tip.load_by_model` behauptete, es sei
dieselbe. Diese Behauptung ist gestrichen. Seit #259 lesen `RQ` und `Tokens`
`load.models[]`: eine Zeile je Modell mit denselben acht Feldern wie eine
Schlüsselzeile, vom Server über die Knoten summiert, für **denselben Zeitraum**
wie die zwei Tabellen darüber (siehe „Der Zeitraum des Last-Blocks" unten). Seit
#264 kommt die gelieferte Rate aus diesem Ledger — eine Spalte, ein Zeitraum;
seit #274 steht in der Spalte selbst die Kapazität des Clusters und die
gelieferte Rate daneben im Tooltip; seit #309 ist diese Kapazität die Summe der
Verteilungsraten `tok/s now`.

**Spalten: `Modell · RQ · Token · Σ tok/s`.**

- `RQ` — Anfragen dieses Modells im gewählten Zeitraum, aus `load.models[]`.
  Ein Wiederholungsversuch ist ein zweiter Aufruf und zählt erneut, auch an
  denselben Knoten.
- `Token` — Prompt- **plus** Completion-Tokens desselben Modells, in `Mtok`.
  Das Ledger zählt die Aufteilung je Modell; die alte Begründung für die eine
  Spalte („weiß niemand je Modell") gilt nicht mehr. Die Spalte bleibt trotzdem
  eine: die Frage der Tabelle ist, welches Modell die Last trägt, und die Summe
  beantwortet sie. Die zwei Hälften stehen im Tooltip der Spalte.
- `Σ tok/s` — die **Kapazität des Clusters für dieses Modell** (issue #274,
  Definition seit #309): die Summe der `tok/s now` je Knoten, die die
  Verteilung für die Knoten druckt, die das Modell anbieten —
  `hosts[].series[].total` im aktuellen 5-s-Bucket, also n · per_thread, aus
  demselben `/healthz`, das die Seite ohnehin rendert. Ein Knoten ohne Probe in
  diesem Bucket ist unbekannt, nicht `0`, und geht nicht in die Summe ein; ein
  Knoten mit n = 0 trägt `0.0` bei. Hat kein Knoten eine Zahl gemessen, steht
  `—` in der Zelle, nie `0`. `tg_tps` bleibt, wo es hingehört (die Zelle
  `tok/s` am Modell und `÷ n` in der Verteilung): die Rate eines Threads auf
  einem Knoten, gut zur Kalibrierung, keine Kapazitätsmarke. Der Tooltip trägt
  beide Zahlen: die Kapazität mit ihren Beiträgen je Knoten und daneben die
  **gelieferte** Rate des Zeitraums (Σ `completion_tokens` / Σ
  `generation_seconds` aus `load.models[]`, mit Anfragen und Sekunden als
  Probe, unter 30 s Generierung `—`). Der Abstand zwischen „kann" und „liefert"
  ist die Erklärung, nicht der Fehler.

**Warum nicht mehr der Durchschnitt eines Streams.** Bis #274 stand in der
Spalte `⌀ tok/s`, also Σ `completion_tokens` / Σ `generation_seconds`: die
durchschnittliche Geschwindigkeit **eines** Streams über den Zeitraum. Live
zeigte sie 47,3 für DeepSeek, während die beiden Modelkarten 76,3 (M5) und 26,3
(M3) meldeten — die Summe der Karten war 102,6, die Spalte 47,3. Beide Zahlen
waren richtig gerechnet und beantworteten verschiedene Fragen: 47,3 sagt, wie
schnell ein einzelner Stream lief, nicht, was der Cluster für das Modell leistet.
Der Betreiber fragt nach dem zweiten, wenn er entscheidet, ob ein Modell die
Last trägt. Was die Spalte vorher zeigte, ist nicht verloren — es steht als
gelieferte Rate im Tooltip derselben Zelle.

**Warum nicht mehr die Summe der `tg_tps`.** #274 hatte die Spalte auf die
Summe der `tg_tps` je Knoten gestellt — der per-Request-Decode-EMA (alpha 0,3),
also „ein Stream pro Knoten, addiert". Live las die Zelle 58,1, während die
beiden Karten 83,4 (n = 3) und 61,6 (n = 2) meldeten: der Cluster lieferte
≈145 tok/s für das Modell. #309 ersetzt die Definition durch die Summe genau
der Raten, die die Verteilung als `tok/s now` druckt (`hosts[].series[].total`
im neuesten Bucket mit einer Zahl).

**Summe und Reihenfolge.** Sortiert wird nach Tokens absteigend, dann nach
Anfragen, dann nach Name — die Frage „welches Modell trägt die Last" steht in
der ersten Zeile. Die Summenzeile ist `load.models_total`, die Zahl, die der
Server schon addiert hat, wie `keys_total` über der Schlüsseltabelle. Ihre
Kapazitätszelle steht auf `—`: Kapazität ist eine Eigenschaft **eines** Modells,
und die Raten zweier Modelle zu addieren behauptete einen Durchsatz, den
dieselben Knoten nicht gleichzeitig liefern. Die gelieferte Rate des Zeitraums
(der Quotient der beiden Spaltensummen, Σcompletion / Σgeneration) steht in
ihrem Tooltip. Ein Modell ohne Anfragen im Zeitraum bekommt keine Zeile —
abwesend, nicht `0`, dieselbe Regel wie in der Verteilung.

**Der Betreiber hat das am 13.12.2026 entschieden (#279, geschlossen):** der
Zeilensatz dieser Tabelle folgt dem gewählten Zeitraum, und ein Modell ohne
Verkehr im Fenster bekommt **keine** Zeile — absichtlich. Der Modelle-Tab
beantwortet eine andere Frage: er trägt `tg_tps` weiter, solange ein Modell
resident im Leerlauf steht, und sagt damit, was die Maschine *kann*; diese
Tabelle sagt, was im Zeitraum *geschah*. Zwei Fragen, zwei Zeilensätze, und
keiner von beiden ist der andere.

**Kein Balken.** Leerlauf, Lädt, Prefill und Decode sind Zustände eines
**Knotens** über die Zeit; eine Aufteilung von Knoten-Zeit auf ein Modell gäbe
es nur als Schätzung. Die Rate ist die einzige Zeitaussage, die je Modell
gemessen wird.

| Kennzahl | Definition | Quelle |
|---|---|---|
| **RQ** | Anfragen dieses Modells im gewählten Zeitraum, über die Knoten summiert. | `/healthz → load.models[].requests` |
| **Token** | Prompt- plus Completion-Tokens dieses Modells im selben Zeitraum, in `Mtok`. | `/healthz → load.models[].prompt_tokens, completion_tokens` |
| **Summe** | Die Summenzeile der Tabelle — die Zahl des Servers, nicht eine zweite Addition der Seite. | `/healthz → load.models_total` |
| **Σ tok/s** | Kapazität des Clusters für dieses Modell: Summe der `tok/s now` je Knoten (`hosts[].series[].total` im aktuellen 5-s-Bucket) über die Knoten, die es anbieten; `null` zählt nicht, n = 0 trägt `0.0` bei, ohne Messung `—`. `tg_tps` bleibt die Rate eines Threads (Modellzelle `tok/s`, Verteilung `÷ n`). Die gelieferte Rate des Zeitraums (Σ completion_tokens / Σ generation_seconds, unter 30 s `—`) steht im Tooltip; die Summenzeile hat keine Kapazität. | `/healthz → hosts[].series[].total` und `load.models[].completion_tokens, generation_seconds` |

### Der Zeitraum des Last-Blocks (issue #259)

Der Block beantwortet eine Frage — „was trug die Last" — und tat es für zwei
Zeiträume: Knoten- und Schlüsseltabelle für das Ledger seit dem letzten Reset
(auf der laufenden Installation 9 087 Anfragen und 1,18 G Tokens), die
Modelltabelle für die 900-s-Serie (7 Anfragen, 213 777 Tokens). Zwei Zahlen
unter einer Überschrift, die nach derselben Frage klingt, sind keine zwei
Ansichten, sondern zwei Antworten. Seit #259 wählt **ein** Umschalter die
Spanne für alle drei Tabellen und beide Summenzeilen.

**Fünf Knöpfe, ein Token.** `15 min`, `24 h`, `7 Tage`, `30 Tage` und
`seit Reset`; die Vorgabe ist `seit Reset` — der Zeitraum, den der Block vor
#259 immer zeigte. Die Wahl liegt in `localStorage['ripple_load_period']` (eine
Ansicht, kein Serverzustand), ein unbekannter gespeicherter Wert fällt auf die
Vorgabe zurück, und der Abruf trägt sie als `?period=`. Die Vorgabe selbst geht
**ohne** Parameter: fehlt `period`, liest der Server `reset` — derselbe Abruf
wie vor #259, und ein älterer Server versteht ihn unverändert. Der Server
antwortet mit dem angewandten Zeitraum (`load.period`), der Länge
(`load.window_seconds`) und dem Beginn (`load.since`); die Seite zeichnet den
Umschalter nur, wenn `load.period` da ist. Ein Server ohne die Angabe bekommt
den Block von vorher — keine leeren Tabellen, kein Knopf, der nichts bewirkt.

**Zwei Auflösungen, keine Glättung.** Der Block liest auf zwei Ebenen — der
5-s-Serie und den Zeilen des Ledgers —, und der Zeitraum entscheidet, welche
antwortet:

| Zeitraum | Zahlen aus | Auflösung |
|---|---|---|
| `15 min` | Ledger-Fenster der letzten 900 s **und** die 5-s-Serie | 5 s |
| `24 h` | Ledger über die Spanne | die Zeilen des Ledgers |
| `7 Tage` | Ledger über die Spanne | die Zeilen des Ledgers |
| `30 Tage` | Ledger über die Spanne | die Zeilen des Ledgers |
| `seit Reset` | Ledger seit dem letzten Reset | die Zeilen des Ledgers |
| immer | `tok/s` und die Verteilung | 5 s (die Serie) |

Die Rate und die Verteilung bleiben bei der Serie, **unabhängig** vom
Zeitraum: sie messen, was die Knoten in den letzten Sekunden taten, und eine
Rate über 30 Tage gäbe es nicht als Messung, sondern als Mittelwert. Die Seite
interpoliert nichts: ein Zeitraum ohne Daten ist eine leere Tabelle, keine
geglättete Linie.

**Die ehrliche Grenze.** Das Ledger wird nicht rückwirkend gefüllt — es beginnt
mit dem Aufsetzen der Installation (und von vorn mit jedem Reset). Ein
30-Tage-Blick auf eine drei Tage alte Installation ist deshalb nicht kaputt, er
ist **jung**. `load.data_since` nennt den frühesten Zeitpunkt, für den irgendein
Bucket antworten kann; liegt er später als der Beginn der gewählten Spanne,
sagt die Unterzeile **jeder** Tabelle „Daten seit …". Ohne diesen Zusatz sähe
ein kurzer 30-Tage-Blick wie ein Datenverlust aus. Bei `seit Reset` ist
`load.data_since` der Reset selbst, und die Unterzeile sagt es in den Worten des
Ledgers („seit 14:03“).

### Zwei Fristen, die herunterzählen (issue #34)

Zwei Zahlen auf der Seite sind Fristen und standen bis dahin als feste Werte da:
die Restzeit eines Ladevorgangs (`142 s`) und die eines Threads (`1800 s`). Beide
zählen jetzt lokal herunter — ohne neuen Abruf, ohne Neuzeichnen des Blocks.

- **Die Uhr ist die des Servers.** `GET /healthz` trägt `server_time`
  (Epoche-Sekunden). Die Seite rechnet bei *jedem* Abruf
  `offset = server_time − browser_now` und benutzt `browser_now + offset` als
  ihre Uhr. Ein Browser auf einem anderen Rechner mit schiefer Uhr zählt damit
  trotzdem richtig; der Offset wird bei jedem Abruf neu gesetzt, damit eine
  driftende Uhr nicht wegläuft.
- **Ein Element, ein Attribut.** Jedes Element, das eine Frist zeigt, trägt
  `data-deadline` (absolutes Ende in Epoche-Sekunden) und
  `data-deadline-kind` (`load` oder `thread`). Der 1-s-Takt schreibt
  ausschließlich `textContent` dieses Elements. Kein Block wird neu gerendert,
  also kein Flackern, kein Scroll-Sprung, kein verlorener Tooltip und kein
  neuer Knoten; nach dem 2-s-Patch wird die Liste der Elemente neu abgefragt,
  damit der Takt die neuen Knoten sieht.
- **Laden.** Ende = `started_at + eta_seconds`. Über einer Minute `m:ss`
  (`2:22`), darunter `n s`. Bei null steht „überzogen" (`load.overdue`) mit der
  Zeit *über* der Schätzung — nie eine negative Zahl und nie „fertig": ein
  Ladevorgang endet durch das Signal von oMLX, nicht durch unsere Arithmetik
  (`docs/loading-state.md`).
- **Thread.** Ende = `fetch_time + ttl_seconds − idle_seconds`, wobei
  `fetch_time` die `server_time` des Abrufs ist, zu dem `idle_seconds` gemessen
  wurde. Über einer Minute Minuten (`27 min`), darunter Sekunden. Bei null steht
  „frei" (`threads.free`): die TTL räumt den Thread binnen 30 s ab, null heißt
  „gleich weg" und nicht „weg". Die feste TTL selbst steht im Tooltip, nicht
  mehr in der Zeile.

### Der Parameterblock (6.5, issue #78)

`6.5 Parameter` war eine Liste dessen, was gilt, und sagte es selbst:
„Änderungen bedeuten: Konfigurationsdatei bearbeiten und neu starten". Das
stimmt für Identität und Transport und ist für Routing-Policy falsch — wer einen
Knoten eine Stufe zurücknehmen oder einen Rebind-Sturm beenden will, hätte dafür
jede laufende Anfrage verloren.

Der Block hat seit #78 **drei Spalten hinter den zwei Bezeichnern**: den **Wert
in Kraft**, seine **Herkunft** (`config.yaml` oder `am Feld gesetzt`) und ein
**Zurücksetzen je Zeile**.

- **Die Herkunft wird abgeleitet, nie fest verdrahtet.** Der Server schickt mit
  `/config` zwei zusätzliche Schlüssel: `editable` (welche Pfade sich setzen
  lassen, mit `*` für jede Zeile einer Familie — `hosts.*.weight`) und
  `overrides` (welche tatsächlich gesetzt sind). Steht der Pfad einer Zeile in
  `overrides`, ist sie „am Feld gesetzt" und trägt den Chip in der Farbe der
  Betreiberaktionen (`--maint`); sonst steht dort `config.yaml`. Ein älterer
  Server, der beide Schlüssel nicht kennt, bekommt die Tabelle von vorher: drei
  Spalten, kein Feld, kein leerer Platz, kein Fehler.
- **Ein Feld, kein Dialog.** Eine Zeile, deren Pfad in `editable` steht, trägt
  neben dem formatierten Wert ein Feld in der Schreibweise der Sprache (`0,9`
  auf Deutsch, `0.9` auf Englisch). Enter speichert, Escape stellt den Wert
  zurück, ein Wechsel des Fokus speichert ebenfalls. Ohne Admin-Schlüssel sind
  die Felder aus und der Block sagt warum — derselbe Satz wie in 6.1–6.4.
- **Die Meldung des Laders, wörtlich.** Ein `400` wird nicht übersetzt und nicht
  zusammengefasst: der Satz, den der Lader geschrieben hat, steht neben dem
  Feld, in der Zeile, zu der er gehört.
- **Zurücksetzen** ist ein `DELETE` auf denselben Pfad. Es entfernt den Eintrag
  aus dem Overlay (`~/.ripple/runtime.yaml`); `config.yaml` bleibt unverändert die
  Basis. Danach liest der bestehende 2-s-Takt `/config` neu — kein zweiter
  Auffrischweg, und keine zwei Sekunden mit einer Zeile, die es nicht mehr gibt.
- **Identität und Transport haben kein Feld, sondern einen Grund.** `listen`,
  `log_file`, `log_level`, `affinity.header` und die Identität eines Knotens
  (Adressen, `node_id`, `api_key`, `backend`, Grenzen) stehen mit „Neustart
  nötig: config.yaml ändern und neu starten" da. Ein Feld, das ohnehin einen
  Neustart verlangt, wäre eine Lüge.

**Das Gewicht ist die Ausnahme, die Sorgfalt braucht.** Ein Gewicht, das sich
unter einem laufenden Thread verschiebt, zieht ein Gespräch von seinem
Prefix-Cache weg. Deshalb gilt eine Gewichtsänderung **nur für neue Threads**,
und die Rückfrage nennt vorher die Zahl: „Gewicht 2,5 nur für neue Threads
setzen? 3 laufende Threads behalten ihren Knoten bis zum Ende." Erst das
bestätigte `PATCH` (mit `confirm: true`) schreibt; laufende Threads behalten
ihren Knoten, bis sie enden — keine stille Umverteilung.

Die Spaltenbreiten stehen im `colgroup` (96 · 280 · Rest · 150 · 132 px bei
1440), und `overflow-wrap:break-word` ist die Zusage, dass kein Wort breiter ist
als seine Spalte. Nachgemessen wird das in `tests/test_dashboard.py` an den fünf
Sprachen mit den längsten Wörtern (en, de, pl, cs, el): das breiteste Wort je
Zelle plus Feld plus Polsterung muss in die Spalte passen. Der Block ist früher
in acht von sechzehn Sprachen übergelaufen, solange er rohe Sekunden druckte.

**Der Knoten-Streifen in der Scope-Spalte (issue #131).** Die Spalte wiederholte
den Namen eines Knotens siebenmal — und sagte nirgends, wo seine Zeilen
aufhören. Jede Knotenzeile trägt deshalb links in der Scope-Zelle denselben
sechs Pixel breiten Streifen wie die Flottenkarte, im selben Ton und Muster:
der Platz fällt aus der `node_id`, die `/config` und `/healthz` beide führen,
und wird nicht aus dem Namen neu gebaut — sonst stünde neben der Karte
„alpha" ein anderer Streifen als sieben Zeilen tiefer. Der Streifen steht im
Textfluss, nicht absolut wie auf der Karte (die Zelle ist kein positionierter
Block), und er trägt keinen Text: `aria-hidden`, keine i18n-Id — der Name steht
daneben, ein zweites Wort wäre eine zweite Auskunft. `global`, `placement`,
`affinity`, `discovery` und `proxy` bekommen einen **leeren Slot von genau
derselben Breite** (6 px plus 6 px Abstand): ohne ihn spränge der Text der
Nicht-Knoten-Zeilen um diese Breite nach links, und die Spalte wäre keine
Flucht mehr. Gemessen bei 1440 px: alle 40 Scope-Texte beginnen auf x = 78,5,
keine Zelle läuft über. Beide Tabellen tragen ihn — die mit Feldern und die
read-only-Liste eines älteren Servers. Unter 1100 px wandern zwölf Pixel von
der Parameterspalte in die Scope-Spalte: „placement" lag dort schon vorher
knapp über dem Innenraum, und der Streifen darf die Wertespalte nicht kosten.

**Der Satz zu einer Zeile kommt aus dem Schema, die Übersetzung aus dem Katalog
(issue #144).** Jede Zeile trägt einen Tooltip, der sagt, was der Parameter tut
und wann er greift. Der englische Satz steht in `FIELD_HELP` (`ripple/config.py`)
neben dem Schema und reist als `/config → help` mit — eine umbenannte Einstellung
kann ihre Erklärung damit nicht vergessen, weil beides im selben Commit liegt
(#139). Seit #144 fragt die Seite zuerst den Katalog (`params.help.<pfad>`, für
Knotenzeilen `params.help.hosts.*.<feld>`) und nimmt den Schematext nur, wenn
diese Sprache den Satz nicht kennt. Der Rückfall ist die Bedingung dafür, dass
eine neue Einstellung nicht in 15 Sprachen gleichzeitig erklärt sein muss, bevor
sie ausgeliefert werden darf; `en.json` führt dieselben 31 Sätze wortgleich
(`tests/test_i18n.py:179` prüft die Zahl), damit die zwei Quellen nicht auseinanderlaufen.

### Gründe im Entscheidungsstrom

| Grund | Bedeutung |
|---|---|
| `thread` | Dieses Gespräch hat schon einen Thread auf diesem Knoten — der Prefix-Cache bleibt gültig, nichts wird neu geladen. |
| `new_thread` | Neuer Thread; der Knoten wurde nach aktueller Last und Residency gewählt. |
| `ephemeral` | Einmalige Anfrage ohne Thread: kein Slot, kein Cache, nur die Last entscheidet. |
| `one_shot` | Anfrage, die bewusst keinen Thread hält — Slots und Slot-Eviction gelten für sie nicht. |
| `rebind` | Der Thread wurde auf diesen Knoten umgehängt, um die Verteilung zu glätten. |
| `fallback` | Der erste Knoten scheiterte; die Anfrage wurde auf dem anderen wiederholt. |
| `slot_evict` | Alle Slots waren von idle Threads belegt — der älteste gab seinen Platz her. |
| `model_pinned` | Das Modell ist auf diesem Knoten gepinnt und darf nicht verdrängt werden. |
| `degraded_host` | Der bevorzugte Knoten war degraded; die Anfrage ging an den gesunden. |
| `conflict` | Kein Knoten konnte die Anfrage nehmen, ohne einen laufenden Thread zu verdrängen. |
| `no_healthy_host` | Kein gesunder Knoten bietet dieses Modell an. |
| `unknown_model` | Kein Knoten kennt dieses Modell. |
| `model_list_unavailable` | Die Modellliste eines Knotens war nicht lesbar — ob er das Modell hat, ist unbekannt; 503 statt 404, weil das eine Betreiberfrage ist (Admin-Schlüssel), keine Eigenschaft des Modells. |
| `no_candidate` | Kein weiterer Knoten für einen Retry übrig. |

## 9. Was über FA-22 hinausgeht

Drei Zutaten, die nicht in der Inhaltsliste stehen, aber die Fragen
beantworten, die die Liste aufwirft:

- **Zähler der Flotte** (Anfragen, Fehler, 503/507, Thread-Treffer, neue
  Threads, verdrängt, Rebind) als vierte Tabelle in 2.1. Ohne sie muss man für
  „läuft es?“ zwei Karten addieren; mit ihnen antworten sie für denselben
  Zeitraum wie die drei Tabellen daneben (#265).
- **Thread-Registry.** Die Verteilung zeigt `100 % / 0 %`; ohne den einen
  offenen Thread daneben ist nicht zu sehen, warum. Der Eintrag nennt Schlüssel,
  Modell, Knoten, Züge, Idle-Zeit und TTL und trägt den Löschknopf (#35), der
  den Slot vor dem TTL freigibt.
- **Fußzeile des Protokolls** mit Median, p90 und Fehlerzahl.

Nicht enthalten: Kalibrierung und Parameterliste der heutigen Seite. Beides
gehört nicht zu FA-22 und macht den Entwurf nur schwerer zu beurteilen; #2
entscheidet, ob sie zurückkommen.

## 10. Sprache

Die Seite ist in **16 Sprachen** übersetzt; Englisch ist die Quelle und der
Rückfall, Deutsch ist nicht mehr die feste Vorgabe. Beim Start gilt die
gespeicherte Wahl, sonst `navigator.languages`, sonst Englisch
(`dashboard.js:63-67, 6887`). Bezeichner bleiben in **jeder** Sprache englisch (`inflight`, `tok/s`,
`thread`, `ephemeral`, `healthy`) — weil sie so im Code, in den Logs und in
`/stats` stehen. Ein übersetztes `inflight` wäre im Protokoll nicht
wiederzufinden. Dasselbe gilt für alles, was in `<code>` steht: Pfade, Flags,
HTTP-Methoden, JSON-Schlüssel.

Eine Sprache ist **eine Datei plus zwei Listen**, und alle drei müssen
zusammenpassen:

| Ort | was |
|---|---|
| `ripple/static/i18n/<code>.json` | flach `id → Text`, derselbe Schlüsselsatz wie `en.json` |
| `ripple/static/dashboard.js` | ein Eintrag in `LANGS` mit `code`, `label`, `flag`, `locale` (Intl-Kennung) |
| `ripple/dashboard.py` | ein `<option value="<code>" lang="<code>">` im Selektor |

`tests/test_i18n.py::test_every_catalog_on_disk_is_wired_complete_and_not_a_copy`
läuft über das Verzeichnis, nicht über eine Liste: eine Datei ohne Eintrag in
`LANGS` oder im Selektor fällt genauso durch wie ein Eintrag ohne Datei, ein
fehlender `{platzhalter}` und ein Katalog, der nur abgeschrieben ist.

**Zahlen und Zeiten kommen aus `Intl`**, nicht aus einer Tabelle: `nf()` formatiert
mit der `locale` der Sprache, `clock()` ebenso. Die einzige Ausnahme ist der
Tausendertrenner im Deutschen — CLDR gruppiert seit 2021 mit einem schmalen
Leerzeichen, die Betreiber-Dokumente schreiben `1.234,5`, deshalb ersetzt
`GROUP_DOT` nur im Deutschen das Trennzeichen. Jede weitere Sprache bekommt die
CLDR-Vorgabe; wer dort etwas anderes will, trägt es in `GROUP_DOT` ein und sagt
im Kommentar, warum.

### Prüfstand der Kataloge

Ein Katalog, der wie geprüft aussieht und es nicht ist, ist schlimmer als keiner.
Deshalb steht hier, wer welchen Katalog gelesen hat:

| Katalog | Stand |
|---|---|
| `en.json` | Quelle, vom Betreiber abgenommen |
| `de.json` | vom Betreiber abgenommen (er ist der Leser) |
| `tr.json` | **Entwurf**, maschinell erstellt, noch nicht von einem Muttersprachler gelesen (a colleague) |
| `fr.json` | **Entwurf**, maschinell erstellt, kein Prüfer benannt |
| `it.json` | **Entwurf**, maschinell erstellt, kein Prüfer benannt |
| `es.json` | **Entwurf**, maschinell erstellt, kein Prüfer benannt |
| `pt.json` | **Entwurf**, maschinell erstellt (pt-PT), kein Prüfer benannt |
| `ru.json` | **Entwurf**, maschinell erstellt, kein Prüfer benannt; Pluralformen bewusst umgangen, weil die Kataloge keinen Plural-Mechanismus haben |
| `zh.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt; Bezeichner wie `host`, `thread`, `slot`, `token` bleiben lateinisch |
| `pl.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt; Zählwerte als „liczba …: {n}", um die Pluralformen zu umgehen |
| `hu.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt; Ungarisch steht nach der Zahl im Singular, `count_one`/`count_many` sind deshalb gleich |
| `cs.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt |
| `sk.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt |
| `sl.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt |
| `hr.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt |
| `el.json` | **Entwurf** (2026-11-16), maschinell erstellt, kein Prüfer benannt |

Ein Entwurf darf ausgeliefert werden, solange er als solcher bekannt ist; er darf
nicht als „die türkische Version" beworben werden, bevor ein Muttersprachler
darüber war. Wenn ein Katalog zurückgezogen werden soll, ist es eine Zeile in
`LANGS` und eine im Selektor — die Datei kann bleiben.

### Glossar der zwölf Kernbegriffe

Damit die nächste Sprache nicht neu raten muss: die Wahl jedes Übersetzers für
die Begriffe, die auf fast jeder Seite stehen. Bezeichner (`host`, `thread`,
`slot`, `token`, `prefill`, `decode`, `inflight`) bleiben dort englisch, wo die
Spalte es sagt — das ist die Regel aus dem Abschnitt oben, keine Ausnahme.

| en | de | tr | fr | it | es | pt | ru |
|---|---|---|---|---|---|---|---|
| idle | Leerlauf | boşta | inactif | inattivo | inactivo | inativo | простой |
| loading | Lädt | yükleniyor | chargement | caricamento | cargando | a carregar | загрузка |
| mixed | Gemischt | karışık | mixte | misto | mixto | misto | смешанный |
| requests | Anfragen | istekler | requêtes | richieste | solicitudes | pedidos | запросы |
| share | Anteil | pay | part | quota | parte | parte | доля |
| maintenance | Wartung | bakım | maintenance | manutenzione | mantenimiento | manutenção | обслуживание |
| calibration | Kalibrierung | kalibrasyon | calibration | calibrazione | calibración | calibração | калибровка |
| replication | Replikation | replikasyon | réplication | replica | replicación | replicação | репликация |
| tokens | Tokens | tokenlar | tokens | token | tokens | tokens | токены |

| en | zh | pl | hu | cs | sk | sl | hr | el |
|---|---|---|---|---|---|---|---|---|
| idle | 空闲 | bezczynność | tétlen | nečinnost | nečinnosť | prosto | neaktivno | αδράνεια |
| loading | 加载中 | wczytywanie | betöltés | načítání | načítavanie | nalaganje | učitavanje | φόρτωση |
| mixed | 混合 | mieszany | vegyes | smíšené | zmiešané | mešano | miješano | μικτό |
| requests | 请求 | żądania | kérések | požadavky | požiadavky | zahteve | zahtjevi | αιτήματα |
| host | host | host | host | hostitel | host | host | host | host |
| thread | thread | wątek | thread | vlákno | thread | thread | thread | thread |
| slot | slot | slot | slot | slot | slot | slot | slot | slot |
| share | 份额 | udział | részesedés | podíl | podiel | delež | udio | μερίδιο |
| maintenance | 维护 | serwis | karbantartás | údržba | údržba | vzdrževanje | održavanje | συντήρηση |
| calibration | 校准 | kalibracja | kalibrálás | kalibrace | kalibrácia | kalibracija | kalibracija | βαθμονόμηση |
| replication | 复制 | replikacja | replikáció | replikace | replikácia | replikacija | replikacija | αναπαραγωγή |
| tokens | token | tokeny | token | tokeny | tokeny | tokeni | tokeni | tokens |

## 11. Bekannte Grenzen des Entwurfs

- **Tooltips sind CSS, nicht positioniert.** Im scrollenden Protokollfeld
  würden Erklärungen der untersten Zeilen am Rand abgeschnitten; deshalb hat
  das Feld 52 px Innenabstand nach unten. Eine echte Seite sollte den Tooltip
  per JavaScript positionieren.
- **Der Abzug ist ein Moment.** Die Seite verbindet sich nicht; sie zeigt
  `healthy` auf beiden Knoten. Die anderen vier Zustände sind nur in der
  Legende zu prüfen. Für den Rebuild heißt das: die Zustände einmal erzwungen
  ansehen, bevor die Farben abgenommen werden.
- **Bei 741 px wird der Modellname im Protokoll gekürzt** (vollständig im
  `title`). In der Modelltabelle bricht er um.
- **Kein Leerzustand gezeichnet.** Wie die Seite aussieht, wenn ein Knoten
  `down` ist und die Verteilung keine Threads hat, ist offen.

## 12. Woran der Rebuild (#2) gemessen wird

| Prüfung | Soll |
|---|---|
| Höhe bei 1440 px | unter 2 800 px |
| waagerechter Überlauf bei 741 px | keiner (`scrollWidth == clientWidth`) |
| Telefon (390 px, #134) | 6.5 und Verlauf als Blöcke, jede Wertzelle ≥ 300 px, kein zeichenweiser Umbruch, `scrollWidth == innerWidth` |
| Spaltenkopf-Schrift | ≥ 12 px |
| Zahlen ohne Tooltip | 0 |
| Tooltip ohne Quelle | 0 |
| Zustände in Graustufen | fünf unterscheidbare Formen |
| Speicherbalken | Decke als sichtbare Kante, harte Grenze markiert, Füllung gemessen, Schätzungsüberschuss schraffiert |
| Volle Reloads beim 2-s-Tick | 0 — `apply()` schreibt nur geänderte Knoten (`tests/dashboard_dom_stub.js` zählt die Patch-Aufrufe) |
| `/healthz → hosts[].used_bytes_measured` | je Knoten vorhanden, Summe der `actual_size`; `0` zählt, `null` wird übersprungen |
| FA-22-Punkte 1–4 | in unter zehn Sekunden auffindbar; die Abschnitte tragen die Nummern der Liste |

Die Vorlage erfüllt die ersten sechs Zeilen. Die beiden Zeilen davor prüft der
Testlauf (`tests/test_dashboard.py`, `tests/dashboard_dom_stub.js`); die letzte
ist die Frage, die der Betreiber beantwortet.
