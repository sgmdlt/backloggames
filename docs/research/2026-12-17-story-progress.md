# Story progress of a Steam game: is there a data source?

Date: 2026-12-17. Method: a few single fetches and searches, no crawling, no logins.

## Answer

No source found that gives a user's main-story progress for a Steam game, or that exposes a story/missable flag per Steam achievement through an open API. Steam's own API has no achievement category or type field and no progress field. The achievement sites either block plain requests (403) or show no story label for Steam games, and none documents a public API. The only system with a real "progression / win condition" label is RetroAchievements, but it is an emulator project and does not cover PC/Steam games. Practical fallback: treat the field as discrete (not started / started / finished), using playtime vs HLTB hours plus "last achievement unlocked" signals, and let the user mark "finished" manually.

## Table

| Source | Story/missable label? | Access | Terms | Verdict |
|---|---|---|---|---|
| Steam Web API (ISteamUserStats) | No (not documented) | Key, already used | Steam API terms | No help beyond what we have |
| Steam Rich Presence / cloud saves | No | Per-game, game-defined, not exposed in Web API | n/a | Dead end |
| TrueSteamAchievements | Unverified for Steam; TrueAchievements (Xbox) walkthroughs report "main storyline" counts | 403 on plain fetch | Unverified | Unusable without browser emulation, no API found |
| Exophase | Not seen | 403 on plain fetch | FAQ blocked | No |
| Completionist.me, SteamHunters | Not seen | 403 on plain fetch | Unverified | No |
| AStats, MetaGamerScore, achievementstats | Not checked in depth | n/a | n/a | Unverified |
| HowLongToBeat | Per-user "Completed" status exists on site | No official API; site blocks fetch tool | Unverified | Not importable by username as far as found |
| IGDB | No achievements/progress endpoints | Twitch OAuth | Free non-commercial, 4 req/s | No |
| RAWG | Achievements endpoint (name, description, percent), no labels | Free key | Free: attribution, non-commercial | No story data |
| RetroAchievements | Yes: progression, win condition, missable | API key from account | Be reasonable, rate limited | Not PC/Steam |
| Backloggd, Grouvee, GG.deals, Playnite, GOG Galaxy | Not checked | n/a | n/a | Unverified |
| Open datasets / GitHub | Academic one-off only | Not public | n/a | None usable |

## Notes

- **Steam.** ISteamUserStats lists GetPlayerAchievements, GetSchemaForGame, GetGlobalAchievementPercentagesForApp, GetUserStatsForGame; no category/type/story field documented: https://partner.steamgames.com/doc/webapi/ISteamUserStats . Steamworks says Steam stores only lock/unlock per achievement; progress lives in game-defined stats (https://partner.steamgames.com/doc/features/achievements/ach_guide). Per-game stats via GetUserStatsForGame are arbitrary names, so no generic "story %" exists. Not checked in detail: IPlayerService, Steam Deck, Rich Presence (search found no story-progress API).
- **TrueAchievements family.** A TrueAchievements (Xbox) walkthrough shows a breakdown by category including "main storyline" and "missable" (https://www.trueachievements.com/game/Unwording/walkthrough), so the concept exists on the Xbox side, hand-written per guide. Whether TrueSteamAchievements has it for Steam: unverified; https://truesteamachievements.com/game/Portal-2/achievements returned 403.
- **Exophase / Completionist.me / SteamHunters.** Pages returned 403 (https://www.exophase.com/game/portal-2-steam/achievements/ , https://completionist.me/steam/game/620 , https://steamhunters.com/apps/620/achievements). Search found no API docs or story labels. SteamDB's extension uses SteamHunters data to group achievements by update/DLC (https://steamdb.info/blog/extension-achievements-update), not by story.
- **HowLongToBeat.** Site offers Steam import and a "Completed" status (2022 archive: https://webcf.waybackmachine.org/web/20220430210854/https://howlongtobeat.com). No official API found; https://howlongtobeat.com/faq not fetchable. Profile import by username: unverified.
- **IGDB.** Endpoint index has no achievement or progress data; free for non-commercial use, Twitch app + secret required: https://api-docs.igdb.com/
- **RAWG.** Achievements route exists per third-party listing (https://www.withone.ai/knowledge/rawg/conn_mod_def%3A%3AGKTwir_820A%3A%3AiwhfJOnYS8-MRRkBLkeulA), fields id/name/description/image/percent; no label. Terms (attribution link, free non-commercial, 20k req/month): https://rawg.io/apidocs . Official docs https://api.rawg.io/docs/ returned 502.
- **RetroAchievements.** Progression (unmissable story steps), Win Condition (true ending), Missable types; game "beaten" when all progression + win condition earned: https://docs.retroachievements.org/guidelines/content/progression-and-win-condition-guidelines.html . API needs a key and asks for reasonable usage: https://api-docs.retroachievements.org/ . Docs/FAQ mention no PC/Steam support (https://docs.retroachievements.org/general/faq.html); the API reference page did not show whether the type field is returned (unverified).
- **Datasets.** One Springer paper hand-filtered "progression-based" achievements on the main single-player path for ~5.5k Steam games (https://link.springer.com/chapter/10.1007/978-3-319-66715-7_65); data not found as a public download. A Mendeley set hand-evaluates "game completion" achievements for a random sample (https://data.mendeley.com/datasets/jc37n76wyt), too small. No GitHub project mapping achievements to story found.

## Unverified

TrueSteamAchievements, Exophase, Completionist.me, SteamHunters (all 403); HowLongToBeat profile/API; AStats, MetaGamerScore, achievementstats, Backloggd, Grouvee, GG.deals, Playnite add-ons, GOG Galaxy; IPlayerService; Steam Deck progress data; RetroAchievements type field in API responses.

## Measured on finished games

Share of unlocked achievements for finished games, 2026-12-17. "Common" = unlocked by at least 40% as many players as the game's most common achievement.

| Game | All | Common |
|---|---|---|
| Puzzle game with a co-op campaign | 18% | 29% |
| Short narrative game | 22% | 40% |
| Short horror game with secrets | 28% | 80% |
| Roguelike | 96% | 100% |

Asking an LLM to pick the story achievements was not evaluated: no API credits.

## Decision

Started / not started.
