# Story format

```json
{
  "id": "mbappe-konsa-arsenal",            // lowercase, digits, dashes; 3-40 chars; also the file name
  "type": "hidden_reason",                 // emotional_result | controversy | local_identity |
                                           // hidden_reason | money_drama | uae_news | uae_weather
  "breaking": false,                       // true = post within ~10 minutes
  "post_after": "2026-12-11T13:00",        // optional, UAE time
  "league": "Champions League",            // shown on the blue pill
  "date": "9 Dec",
  "score": "Arsenal 2-4 Real Madrid",      // required for emotional_result and hidden_reason
  "upset": true,                           // required true for emotional_result
  "slots": {"player": "Mbappé", "club": "Arsenal"},   // fills the hook bank blanks
  "hook": 1,                               // optional: which hook of this type (0, 1, 2)
  "headline_card": ["RAIN CHANCE", "IN 4 EMIRATES"],  // uae_* only: 1-3 lines, max 18 chars each
  "hook_ml": "Malayalam line under the hook",
  "beats": [                               // 2 to 5
    {"card": "Goal 1 · under 2 min",       // max 28 chars
     "text": "One plain sentence, max 120 chars.",
     "ml": "Malayalam line"}
  ],
  "question": "KONSA OR THE SYSTEM?",      // last card; optional
  "question_ml": "Malayalam line",
  "caption": {"en": "...", "ml": "...", "hi": "...", "bn": "...", "search": "keywords people type"},
  "hashtags": ["#Mbappe", "#RealMadrid", "#ChampionsLeague"],   // max 3 used
  "sources": ["https://..."]               // required
}
```

## Hook bank (by type)

| type | hook 0 | hook 1 | hook 2 | slots needed |
| --- | --- | --- | --- | --- |
| emotional_result | EMBARRASSED AGAIN | NOBODY SAW THIS | HE CAME BACK | big_club + small_team / big_club / player |
| controversy | PENALTY? YES OR NO | VAR WRONG AGAIN? | IS HE RIGHT? | - / - / manager |
| local_identity | WHICH CLUB, MALAYALI? | KERALA'S OWN | MALAYALI {CLUB} FANS | - / league_name / club |
| hidden_reason | NOBODY SAW THIS | SAME MISTAKE. TWICE. | NOT THE STRIKER | - / player / club |
| money_drama | {FEE}. NOW LOOK. | {FEE} BID | CHEAP IN JANUARY | club + fee / club + fee / player |
| uae_news, uae_weather | uses headline_card | | | |

The builder rejects a story (to `stories/rejected/` on the server, with a reason) if a blank is
unfilled, text is too long, the score or sources are missing, or an "emotional result" is not an upset.
