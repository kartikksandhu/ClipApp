# Changelog

## 0.2.0
**Better clips**
- Stricter AI prompt: hook in the first sentence, understandable without context, clear payoff, no greetings or filler
- AI reads overlapping parts of the transcript and sees real start and end times for each line
- Clip times are snapped to sentence boundaries; weak, invalid or overlapping picks are rejected
- New "What kind of moments?" field to steer the AI

**Better titles and descriptions**
- Second AI pass per clip: title, on-screen hook, description, hashtags and search tags
- Descriptions end with a link to the source video; Lite creates titles from the transcript
- Copy buttons for title, description and tags; everything is also saved in `upload_info.txt`

**Better editing**
- Dead-air removal with re-timed captions (can be turned off)
- Voice clean-up and loudness set to -14 LUFS
- Optional text in the last 2 seconds
- Names/keywords field so speech recognition spells jargon correctly

**Fixes**
- Packaged app starts correctly (launcher and no-console fixes)
- Speech recognition no longer depends on PyAV (fixes the `metadata_errors` error)

## 0.1.0
- First version: setup by PC strength, link or file to captioned vertical clips
