# Feat. data

Everything the game knows lives in these three files. Edit them on GitHub (open the file, click the pencil icon, change it, then **Commit changes**). The live site updates about a minute later.

One record per line, so each change is easy to spot.

## puzzles.json: the daily schedule

```json
{"date": "2026-12-12", "start": "Taylor Swift", "target": "Snoop Dogg"}
```

- `date` is the day the puzzle runs, in each player's own time zone (YYYY-MM-DD).
- `start` and `target` must match names in `artists.json` exactly, capitals and accents included.
- A pair is skipped if the artists aren't connected, or if a name is misspelled.
- **If a day has no puzzle**, the game picks one automatically from well-connected artists (same pair for everyone that day). The site never goes blank, but hand-picked puzzles are better.
- `launch` is the date of puzzle No. 1. It sets the "No. 4" puzzle number.

Rules for a good pair:
- Both artists are famous and have plenty of features.
- Par (the fewest links) is 2 to 4, with 5 for an occasional hard day.
- The two artists aren't direct collaborators. That would be a one-move puzzle.

## artists.json: who's in the game

```json
{"name": "Ye", "aliases": ["Kanye West", "Kanye"], "genre": "rap", "clues": ["Chicago producer-rapper who now goes by Ye", "Made \"Gold Digger\" and \"Stronger\""]}
```

- `name`: the name the game shows. Required.
- `aliases`: other names players might type. Optional.
- `genre`: optional. One of `rap`, `pop`, `smooth`, `country`, `rock`, `electronic`, `idol`, `club`, `indie`. It's shown on artist cards.
- `clues`: optional. Two hint clues, vague first, then specific. Without them, the game writes automatic clues from the data.

An artist only appears in the game if they have at least one link in `links.json`.

## links.json: who featured with whom

```json
{"a": "Drake", "b": "Rihanna", "songs": [{"title": "Work", "plays": 1234567}]}
```

- One line per pair of artists. Both names must match `artists.json`.
- `songs` lists the credited songs they made together. When there are several, the game shows a different one each day.
- `plays` is the song's listen count from ListenBrainz. Optional for songs you add by hand.

To **add a missing feature**, add a line. To **remove a wrong one**, delete its line, and make sure the line before it still ends with a comma and the last line doesn't.

## manual_links.json: features the data misses

Same format as `links.json`. Use it for real collaborations that aren't officially credited, or that the databases miss. Example:

```json
{"a": "Elton John", "b": "Ye", "songs": [{"title": "Good Morning", "plays": 0}]}
```

Put hand-added links **here, not in `links.json`**: `links.json` is rebuilt automatically, but this file is never overwritten.

## Where the data comes from (and how it refreshes)

`artists.json` and `links.json` are built on GitHub's own computers by the **Refresh music data** action (`.github/workflows/refresh-data.yml`), using the script in `tools/`:

- **Sources:** ListenBrainz (popularity, each artist's songs and everyone credited on them) and MusicBrainz (artist lookups).
- **When:** automatically on the 1st of each month, whenever `tools/seeds.txt` or `tools/fixes.json` changes, or by hand from the **Actions** tab (Refresh music data, then Run workflow).
- **What it keeps:** clues, aliases and genres in `artists.json`, everything in `manual_links.json`, and the whole puzzle schedule.
- **To add an artist:** add their name to `tools/seeds.txt`. Use `Name | MusicBrainz ID` for names that are easy to confuse.
- **To fix a display name or remove a wrong artist:** edit `tools/fixes.json`.
- **Setup, once:** the action needs a free ListenBrainz token saved as a repository secret named `LB_TOKEN` (Settings, then Secrets and variables, then Actions).
