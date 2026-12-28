# Documented nutrition bases, package sizes and servings

Open Food Facts stores the label values in fields named `…_100g` whether the label says "per 100 g" or "per 100 ml".
The field name therefore proves nothing. The offline index keeps three things apart:

- **Nutrition basis**: per 100 g or per 100 ml. This is the unit of the product in the app.
- **Package size**: the record's `quantity`. If an amount is missing its unit or demonstrably wrong, use the net
  content that a checked label states (`package-evidence.tsv`). Otherwise the text stays as it is and gives no package
  portion.
- **Serving**: an amount in the product's own unit, offered as a portion ("1 Riegel = 55 g"). It is stored in the index
  columns `serving_name` and `serving_amount`.

None of the three is converted into another. A package in ml never decides a basis per 100 g, and a serving in g is
never offered for a product per 100 ml.

## When a basis counts as documented

`Scripts/off_index/evidence.py` decides this during every index build.

1. **Checked statement** in `unit-evidence.tsv`: a label photo or a manufacturer page.
   - It applies only while the record still has the checked energy (`kcal`, within 2 %). If the values change in a later import, the product is decided again.
   - It also corrects a unit that the record states itself. The whole-index photo check of 18.12.2026 found 4,739
     such products whose label states the other basis (3.7 % of the 129,745 products whose photo decides), plus 5
     from manufacturer pages. See `BERICHT.md`.
2. **Label entered per serving in ml** (`off_serving_set`). This applies only to records that do not decide the unit themselves, and all of these must hold:
   - the record has only nutrition tables entered from the package per serving, in ml;
   - the stored per-100 values are exactly those values scaled to 100 (within 2 % or 1 kcal).

   A serving "in g" is not evidence: g is the form's default, and 23 of 249 such servings contradicted the label photo.
   A serving in ml on something sold by weight or solid is a typing slip.
3. **Otherwise the shared unit rules** in `units.py`. Names, categories and package shapes are never documented evidence, and the index keeps those rule names apart (`unit_rule` in the staging database).

## When a serving is offered

A serving is offered only when a label photo states it (`serving-evidence.tsv`). Open Food Facts computes the values
per serving from the serving size, so energy that matches proves only the arithmetic, not the amount: 99 of 2,039
servings checked against a label that states one had another amount (Müller Milchreis 1,280 g instead of 180 g).

The amount itself comes only from a nutrition table that Open Food Facts records as entered from the package per
serving, in the product's own unit. All of these must hold:

- its energy is the per-100 energy for that amount (within 3 % or 1 kcal);
- the serving text does not state another amount in that unit;
- the amount is not exactly 100 g or 100 ml. Such a "serving" copies the values per 100: in the photo sample, every one whose label states a serving stated another amount.

The name comes from the serving text: "1 slice (25 g)" is a Scheibe, "2 slices (50 g)" is a Portion.

A bare amount on a bar is called "Riegel" only when the package holds exactly that amount ("55unknown" or "55 g", with a 55 g serving). The product name alone does not say how much one bar weighs.

## unit-evidence.tsv

| Column | Meaning |
|---|---|
| `code` | Barcode as an integer, without leading zeros |
| `unit` | `g` or `ml` |
| `evidence` | Kind of evidence: `off_serving_set`, `off_photo` or `manufacturer` |
| `kcal` | Energy per 100 at the time of the check; the statement applies only to these values |
| `reference` | The serving table, the OFF image id, or the manufacturer page |
| `basis_text` | Short text that states the basis, e.g. "Nährwerte pro 100 ml" |
| `checked` | Date of the check |

How each kind was checked:

- **`off_photo`**: the text recognition of the product's own nutrition photo on Open Food Facts is read. A photo decides only when all of these hold:
  - it names exactly one basis, "100 g" or "100 ml";
  - it shows the stored energy (kcal, or kJ consistent with it);
  - it does not show values for the prepared product.

  All photos of a product that decide must agree.
- **`manufacturer`**: the manufacturer record lists this exact barcode. Its table must also meet both of these:
  - it states the basis ("pro 100 ml" and not "100g/ml zubereitet"), or its portion in g or ml scales exactly to the per-100 values;
  - its energy agrees with the record.

Photo rows of the whole-index check (comment line "Gesamtprüfung") passed a second reading as well:
`strict_check.py` needs the basis next to the matching energy and outside a preparation note, and `census_accept.py`
leaves out values of prepared food, capsule and tea drinks, powders per 100 ml, and labels that name the other basis
anywhere. A blind reading of 150 rows confirmed 149; for the online-sold brands all 88 candidates were read and
86 taken over (BERICHT.md).

## serving-evidence.tsv

| Column | Meaning |
|---|---|
| `code` | Barcode as an integer |
| `unit` | `g` or `ml`, the product's unit |
| `amount` | The serving the label states; the index serving must be this amount (within 2 % or 0.5) |
| `evidence` | `off_photo` |
| `reference` | The OFF image id |
| `label_text` | The text recognition excerpt with the serving ("pro Portion (30 g)", "1 Riegel = 55 g") |
| `checked` | Date of the check |

`serving_check.py` finds the serving word directly before the amount. Two rows were checked by hand because the
label states the amount in another form ("75 g raw rice", "42 g when prepared").

## package-evidence.tsv

| Column | Meaning |
|---|---|
| `code` | Barcode as an integer |
| `recorded` | The record's package text at the time of the check; the row applies only while the record still says this |
| `package` | The net content the label states, e.g. "750 g" or "12 x 55 g" |
| `evidence` | `off_photo` or `off_photo+manufacturer` |
| `reference` | The OFF image id or links to the photo and manufacturer |
| `label_text` | The relevant quantities or photo excerpt (the estimate sign ℮ often reads as "e") |
| `checked` | Date of the check |

For an incorrect amount the label photo and manufacturer must confirm the new size for this box.

For a missing unit, what counts as a stated net content:

- The same number must appear with g, ml, kg or l, together with either:
  - the estimate sign ℮, or
  - a word such as Füllmenge, Nettogewicht, Inhalt, net weight or poids net.
- These do not count:
  - a drained weight;
  - a weighed article with a price per kg, because that label describes one pack only;
  - "100 g" without such a word, because it is the head of the nutrition table.

Every row was also read by hand.

## prepared-evidence.tsv

The checked label states nutrition and serving weight for the prepared product. The package weight belongs
to the dry mix. The index appends “(zubereitet)” and leaves the package field empty so the prepared values
cannot be multiplied by the dry pack size. The serving stays unchanged. Applies only to the same barcode,
package text, unit, energy per 100 (rounded to two decimals) and serving weight. The label links are in the file.
The label can itself be inconsistent (Komet 4012281320605, kJ vs kcal per portion). No energy is inferred here.

## value-evidence.tsv and withheld.tsv: values recognised as wrong

For a few products the stored values themselves are wrong, not only their unit: Open Food Facts converted them with a
wrong serving, took the drained or prepared column, or stored the values of another product. They were checked one by
one against the product's own label photo (BERICHT.md, "Bekannte Nährwertfehler").

- `value-evidence.tsv` replaces energy, protein, carbohydrates, fat and fibre with the label's own declaration per
  100 g or 100 ml, in the state the label declares (dry mix as sold, pasta uncooked, tuna drained when the table says
  so). Empty `fiber` means the label does not state it. "<0.5 g" is stored as 0.5, as Open Food Facts does.
- `withheld.tsv` leaves a product out of the index when its values are wrong and no declaration for the named product
  exists.

Both apply only while the record still has `previous_kcal` (within 2 %) and, for corrections, the `unit` the label
states. Unit and serving are decided on the record before the values are replaced. A corrected product gets a new ID
in the app. Past diary entries keep the definition they were saved with. On iOS, favourites follow the current catalogue.

| Column | Meaning |
|---|---|
| `code` | Barcode as an integer |
| `unit` | `g` or `ml`, the basis of the label's table |
| `kcal`, `protein`, `carbs`, `fat`, `fiber` | The label's values per 100 |
| `previous_kcal` | The record's energy when it was checked |
| `previous_macros` | Optional additional check on prior protein, carbohydrate, fat and fibre per 100, space-separated and rounded to two decimals |
| `evidence` | `off_photo`, or `off_photo+manufacturer` when the manufacturer page for the same barcode agrees |
| `reference` | The OFF image id and how it was read |
| `label_text` | The label's values as printed |
| `checked` | Date of the check |

For the two US Quest boxes checked on 2026-12-27 the label and manufacturer give values for a 60 g bar.
Scale those by 100/60. [US total carbohydrate](https://www.accessdata.fda.gov/scripts/InteractiveNutritionFactsLabel/assets/InteractiveNFL_TotalCarbohydrate_October2021.pdf)
includes fibre. Subtract the fibre once to report it separately, keeping polyols in carbohydrate
([EU 1169/2011, Annex I](https://eur-lex.europa.eu/eli/reg/2011/1169/oj?locale=de)).
Use declared kcal, including when erythritol is present. The two rows require the checked prior macros
as well as the checked energy so a later correction with unchanged kcal wins.

## Check serving declarations against the raw source

Use the extract and index of the same export. For a staged phone package select its barcodes with `--phone`.
For the search server use the matching staging file and server directory with the manifest and TSV parts.

```sh
python3 -I Scripts/off_index/check_serving_source.py staged.sqlite phone-review.jsonl world/world-*.jsonl.gz --phone OFFProducts.sqlite
python3 -I Scripts/off_index/check_serving_source.py staged.sqlite server-review.jsonl world/world-*.jsonl.gz --server server
```

The report lists barcodes whose recorded serving energy differs from the original per-100 energy scaled
to that amount by more than 3 % and more than 1 kcal. Only comparable units and tables marked as sold
count. Missing serving declarations are outside this check. A conflict calls for a label review and may
already have been handled by the serving filter. This check never changes or removes a product.

`Validation/search-2.0/units/BERICHT.md` describes how the rules were measured on products whose unit, package or
serving is known independently, and how many products they decide.
