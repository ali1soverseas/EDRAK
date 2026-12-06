# Arabic Translation Evaluation Report

These 189 sentences are brief 0011. They were translated on this machine. Nothing was sent to a translation API. The weights stay in the local Hugging Face cache. Speed below was measured again on the GPU on 24 Nov 2026.

## Models

| | English → Arabic | Arabic → English |
| --- | --- | --- |
| **Model** | `Helsinki-NLP/opus-mt-en-ar` | `Helsinki-NLP/opus-mt-ar-en` |
| **Family** | Marian (OPUS-MT), 6 encoder layers, 6 decoder layers, 8 attention heads, width 512 | Marian (OPUS-MT), same layout |
| **Parameters** | 76,880,210 | 76,896,626 |
| **Where it runs** | Local | Local |
| **Device** | GPU | GPU |

This evaluation used the English → Arabic model. The Arabic → English model is the reverse model kept for tagging an Arabic decision reason. It did not produce these sentences.

The model runs on the NVIDIA GeForce RTX 4060 Laptop GPU. This pass used PyTorch 2.7.1+cu118, and the weights were on `cuda:0`. Decoding is greedy (`num_beams=1`) with a maximum length of 256 tokens. The translator sends up to 8 sentences in one batch.

## Speed

Measured on the RTX 4060 for these 189 sentences. The weights were already on disk.

| Pass | Wall time | Per sentence |
| --- | --- | --- |
| Load the model onto the GPU | 8.6 s | |
| 189 sentences, one at a time, model already loaded | 64.9 s | 0.34 s mean, 0.25 s median (2.9 sentences/s) |
| Same 189 sentences in batches of 8 | 27.0 s | 0.14 s (7.0 sentences/s) |
| Same 189 sentences in batches of 32 | 13.5 s | 0.07 s (14.0 sentences/s) |

One at a time, the slower sentences reach about 0.81 s (95th percentile). A short sentence such as “The market is opening.” takes about 0.06 s once the model is on the GPU. Peak GPU memory for the batched pass was about 600 MB.

## Pipeline

The translation agent runs when data is pulled from the database. The text is split into sentences, and each sentence is hashed and looked up in `text_translations`. A sentence already in that table is left as stored. A sentence that is not found is preprocessed, translated, then postprocessed. Those two steps are the text handling below.

## Text handling

**Before the model**

- A paragraph of at least 90 characters is split on `. `, `! `, and `? `. Shorter text stays one unit.
- A word written twice in a row is kept once. Tatweel and a run of the same Arabic letter are removed.
- Hyphens and dashes become spaces, except inside parentheses, which are left as written.
- Curly quotes become straight quotes.
- Parentheses, acronyms, known names, and capitalised words are replaced with markers so the model leaves them unchanged. A capitalised word that only opens a sentence is left as ordinary English.

**After the model**

- HTML escapes are undone, and Eastern Arabic digits are turned back into Western digits.
- Markers are replaced with the original names, acronyms, and parentheticals. Leftover angle brackets are removed.
- A leftover “the” becomes ال. A leftover “a” or “an” is removed. An all-caps token such as THE stays as written.
- A kept English token the model dropped is appended at the end of the sentence.
- If the sentence is blank, unchanged, or has no Arabic, ordinary words are translated one by one and spliced back in.
- A result that still fails those checks is not stored. This report shows that as not successful, and the sentence file shows it as “none”.

## Results

| Outcome | Sentences | Share |
| --- | --- | --- |
| **Successful total** | **148** | **78.3 %** |
| **Not successful total** | **41** | **21.7 %** |

## Recommendations

1. Keep every number and price: restore the ASP prices in #31 and #32 and the count in #35, and fix the digit order in #33.
2. Reject any output that mixes in lowercase English words, stray symbols or text that is not in the source (for example #39, 50, 64 and 141).
3. Stop names being duplicated or moved out of place.
4. Add a glossary for on‑premise, roadmap, cloud‑native, obsolete and consumption‑based pricing, keep a do-not-translate list for company and product names, and retry #182 instead of returning “none”.