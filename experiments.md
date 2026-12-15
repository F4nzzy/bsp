# Experiments log

All tests on the 30 labelled events in `events/`, compared with `manual_labels.csv`
(21 of 30 are Financials, so always answering Financials would score 70%).

## Week 5 (November 2026)

### Speed: models in parallel
| Setup | Time |
|---|---|
| Before: models one after another | about 10 s per event |
| Models in parallel, 4 events at a time | 30 events in 111 s (about 3.7 s per event) |
| One event on the webpage (via MCP) | about 10 s |

### Accuracy per model
| Model | Correct |
|---|---|
| claude | 90% |
| qwen | 87% |
| laya | 53% |
| laya_choice | 13% |
| vote (claude + qwen + laya) | 90% |

### laya_choice: can rewording fix it?
laya_choice answers Information Technology for almost every event.

| Version of the question | Correct | Most common answer |
|---|---|---|
| Current | 4/30 | Information Technology x26 |
| Reworded: ask about the victims, ignore the malware/tools | 3/30 | Information Technology x27 |
| Reworded, Information Technology removed as an option | 14/30 | Communication Services x12 |

Conclusion: rewording does not help; with IT removed it just picks the next tech-sounding sector.
(Week 3: dividing by laya's average answer distribution only reached 27%.) laya's choice mode cannot do this task.

### Agreement flag ("check by hand" when no model has more than half the votes)
| Models | Vote correct | Flagged | Mistakes not flagged |
|---|---|---|---|
| claude + qwen + laya + laya_choice | 27/30 | 13 | 0 |
| claude + qwen + laya (new default) | 27/30 | 1 | 2 |
| claude + qwen | 27/30 | 2 | 2 |
| qwen + laya (free setup) | 26/30 | 16 | 0 |
| qwen alone | 26/30 | 0 | 4 |

- laya_choice does not change the vote's accuracy; it only causes flags because it disagrees with nearly everything.
  Removed from the default models (still in the code).
- laya can only change the vote when Claude and Qwen disagree (2 of 30 events). It is kept: it never makes the vote worse,
  and in the free setup it flags every one of Qwen's mistakes.
- The 2 mistakes that are not flagged (Carbanak, Zeus Panda) are events where Claude and Qwen both answered
  Consumer Discretionary and the manual label is Financials: debatable (banking malware, but the victims are shoppers/bank customers).

### laya threshold
| Threshold | laya correct | laya "Not sector-specific" | Vote (claude + qwen + laya) | Free vote (qwen + laya) |
|---|---|---|---|---|
| 0.8 (kept) | 16/30 | 2 | 27/30, 1 flagged | 26/30, 16 flagged |
| 0.9 | 15/30 | 3 | 27/30, 1 flagged | 26/30, 17 flagged |
| 0.95 | 15/30 | 3 | 27/30, 1 flagged | 26/30, 17 flagged |
| 0.99 | 12/30 | 7 | 27/30, 1 flagged | 26/30, 20 flagged |

Conclusion: laya is overconfident (top score 0.96 or higher on 27 of 30 events, right or wrong), so a threshold
cannot separate good from bad answers. Higher thresholds only turn answers into "Not sector-specific".

## Week 6 (December 2026)

### Batch test of the feed URL path (testing.py, models = runpod)
Run locally with Qwen 2.5 7B behind an OpenAI-compatible API (Ollama's /v1), the same way testing.py talks to vLLM on a RunPod pod.

| Test | Result |
|---|---|
| 30 labelled events | 30/30 answered, 26/30 (87%) match the manual labels (same as Qwen through Ollama's own API) |
| 200 newest CIRCL OSINT feed events | 200/200 done in 3.0 minutes (about 68 per minute), 0 failures |
| Sectors of those 200 | 198 Not sector-specific, 1 Consumer Discretionary, 1 Information Technology |

- The newest part of the CIRCL feed is almost all automated lists (Maltrail IOC, KRVTZ-NET IDS alerts) without a written
  description, so "Not sector-specific" is the right answer for them and none is a threat to Banque de France.
- Found while testing: through an OpenAI-style API, Qwen sometimes writes broken JSON (2 of 30 events). The answer reader now
  still takes the "sector" from a broken answer (classify.parse_json).

### AI relevance check (profile agent, is_related, Qwen 2.5 7B), Banque de France, 30 labelled events
| | Events |
|---|---|
| Threats by the rules (same sector / mentions) | 20 |
| The AI said related | 17 |
| Threats found only by the AI | 2 (Carbanak, Zeus Panda: banking malware the vote put in Consumer Discretionary) |
| Financials events the AI called unrelated | 5 (e.g. ransomware on Indian banks: "not relevant, the incident is in India") |
| Time with the AI step | about 21 s for 30 events (votes already saved) |

The AI step and the rules complement each other: the rules catch every same-sector event, the AI catches related events
whose sector vote is debatable, and it also judges geography (which can be too strict for a central bank).

### Company lookups (profile agent)
| Lookup | Result |
|---|---|
| Banque de France | Financials, France, SIREN 572104891, 5,000 to 9,999 employees, Paris, banque-france.fr |
| SIREN "572 104 891" | the same company |
| Deutsche Bank | Germany, Financials, 97,535 employees, db.com |
| Siemens | Germany, Industrials, 370,000 employees, siemens.com |
| Hopital Foch (France) | Health Care, SIREN 408457299, 2,000 to 4,999 employees, Suresnes |
| made-up name | "Nothing found: fill in the profile by hand" |

- Wikidata limits requests: after many lookups in a row it answers "too many requests"; the agent waits and retries,
  then says "Wikidata is busy, wait a minute" instead of guessing.
- The English Wikidata name can differ (Banque de France = "Bank of France"); the agent also matches names in other languages.

### Full CIRCL OSINT feed on a RunPod GPU (testing.py)
Setup: 1x H100 PCIe, vLLM (`vllm/vllm-openai:latest`) serving **Qwen3-32B-FP8** with `--reasoning-parser deepseek_r1`,
`models = runpod`, 32 events at a time. Profile: Banque de France.

| | Result |
|---|---|
| Events | all 1,681 events of the feed, 0 failures, 0 download errors |
| Time | 15.4 minutes, about **109 events per minute** (local Qwen 2.5 7B: about 68 per minute) |
| Accuracy on the 30 labelled events (they are part of the feed) | **27/30 (90%)**, the same as Claude and the vote |

| Model (same 30 labelled events) | Correct |
|---|---|
| Qwen3-32B on the pod | 27/30 (90%) |
| Claude (local run) | 27/30 (90%) |
| Vote: Claude + Qwen 2.5 7B + laya | 27/30 (90%) |
| Qwen 2.5 7B (local) | 26/30 (87%) |
| laya | 16/30 (53%) |

- Its 3 mistakes: Carbanak and Zeus Panda (Consumer Discretionary instead of Financials; Claude gives the same answer and
  the labels are debatable) and Operation Cobalt Whisper (Not sector-specific instead of Industrials).
- It agrees with Claude on 28 of the 30, and with the local vote on 36 of the 40 events in both result files.
- So one free, open model on a rented GPU matches the paid Claude model and the 3-model vote on this test set.

**Sectors found in the whole feed**

| Sector | Events |
|---|---|
| Not sector-specific | 1,212 |
| Financials | 167 |
| Information Technology | 119 |
| Communication Services | 56 |
| Industrials | 53 |
| Consumer Discretionary | 36 |
| Energy | 21 |
| Health Care | 11 |
| Utilities | 4 |
| Real Estate | 1 |
| Consumer Staples | 1 |

| Kind of event | Events | Not sector-specific |
|---|---|---|
| Automated lists (Maltrail IOC 162, KRVTZ-NET IDS 118, Malspam 92, M2M 79) | 451 | 408 (90%) |
| Written reports | 1,230 | 804 (65%) |

Most of the feed has no sector: automated indicator lists have no description, and many reports describe a malware family or
threat actor without naming its victims.

**Threats to Banque de France: 174 of 1,681 events (10%)** (list: `feed_threats_banque_de_france.csv`)

| Why | Events |
|---|---|
| targets the Financials sector | 166 |
| mentions France (other sector) | 7 |
| both | 1 |

- By year: 2016: 36, 2017: 47, 2018: 30, 2019: 24, the rest 0-10 per year; the newest are the "XCTDH Crypto Heist" reports (2025).
- The France mentions catch events a sector match misses, e.g. "revengeRAT targeting France" and a CERT-FR report on Sandworm.
- The AI relevance check was not used in this run (it would add one more model call per event).
