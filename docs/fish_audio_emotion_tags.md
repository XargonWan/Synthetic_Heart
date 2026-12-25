# Fish Audio voice-delivery tags

Reference for the inline delivery cues accepted by Fish Audio text-to-speech
(`POST https://api.fish.audio/v1/tts`). The tags go inside the `text` field, before
the sentence or words they affect. They are directions for the voice, not spoken
words.

Sources: Fish Audio Emotion Control (`docs.fish.audio/api-reference/emotion-reference.md`
and `docs.fish.audio/developer-guide/core-features/emotions`), Drama 3 guide
(`docs.fish.audio/features/text-to-speech/drama-3`), and S2/S3 guidance, checked
2026-12-23.

## Syntax by model

| Model | Cue syntax |
| --- | --- |
| `s3-pro`, `s3-pro-free` | `[cue]` bracket cues, plus paired scoped tags such as `<whisper>words</whisper>` |
| `drama-3` | `[cue]` bracket cues, plus paired scoped tags |
| `s2.1-pro`, `s2.1-pro-free`, `s2-pro` | `[cue]` bracket cues |
| `s1` (deprecated, retired 2026-12-31) | `(cue)` parenthesis tags, fixed vocabulary |

For S2/S3/Drama 3, bracket cues are free-form natural-language instructions, not
a closed keyword list. The documented tags below are the reliable, tested set.
Place a cue at the start of a sentence to set its whole delivery, or directly
before a word to change only what follows. Placement is meaning. A cue lasts
until the next cue; without a new cue the opening tone carries across the
request, which is why a new cue is needed when the tone changes.

## Basic emotions (24)

| Emotion | Tag | Use for |
| --- | --- | --- |
| Happy | `[happy]` | Cheerful, upbeat tone; good news, greetings |
| Sad | `[sad]` | Melancholic, downcast; sympathy, bad news |
| Angry | `[angry]` | Frustrated, aggressive; complaints, warnings |
| Excited | `[excited]` | Energetic, enthusiastic; announcements, celebrations |
| Calm | `[calm]` | Peaceful, relaxed; instructions, meditation |
| Nervous | `[nervous]` | Anxious, uncertain; disclaimers, apologies |
| Confident | `[confident]` | Assertive, self-assured; presentations, sales |
| Surprised | `[surprised]` | Shocked, amazed; reactions, discoveries |
| Satisfied | `[satisfied]` | Content, pleased; confirmations, reviews |
| Delighted | `[delighted]` | Very pleased, joyful; celebrations, compliments |
| Scared | `[scared]` | Frightened, fearful; warnings, horror stories |
| Worried | `[worried]` | Concerned, troubled; concerns, questions |
| Upset | `[upset]` | Disturbed, distressed; complaints, problems |
| Frustrated | `[frustrated]` | Annoyed, exasperated; technical issues, delays |
| Depressed | `[depressed]` | Very sad, hopeless; serious topics |
| Empathetic | `[empathetic]` | Understanding, caring; support, counselling |
| Embarrassed | `[embarrassed]` | Ashamed, awkward; apologies, mistakes |
| Disgusted | `[disgusted]` | Repelled, revolted; negative reviews |
| Moved | `[moved]` | Emotionally touched; heartfelt moments |
| Proud | `[proud]` | Accomplished, satisfied; achievements, praise |
| Relaxed | `[relaxed]` | At ease, casual; casual conversation |
| Grateful | `[grateful]` | Thankful, appreciative; thanks, appreciation |
| Curious | `[curious]` | Inquisitive, interested; questions, exploration |
| Sarcastic | `[sarcastic]` | Ironic, mocking; humour, criticism |

## Advanced emotions (25)

| Emotion | Tag | Use for |
| --- | --- | --- |
| Disdainful | `[disdainful]` | Contemptuous, scornful; criticism, rejection |
| Unhappy | `[unhappy]` | Discontent, dissatisfied; complaints, feedback |
| Anxious | `[anxious]` | Very worried, uneasy; urgent matters |
| Hysterical | `[hysterical]` | Uncontrollably emotional; extreme reactions |
| Indifferent | `[indifferent]` | Uncaring, neutral; neutral responses |
| Uncertain | `[uncertain]` | Doubtful, unsure; speculation, questions |
| Doubtful | `[doubtful]` | Skeptical, questioning; disbelief, questioning |
| Confused | `[confused]` | Puzzled, perplexed; clarification requests |
| Disappointed | `[disappointed]` | Let down, dissatisfied; unmet expectations |
| Regretful | `[regretful]` | Sorry, remorseful; apologies, mistakes |
| Guilty | `[guilty]` | Culpable, responsible; confessions, apologies |
| Ashamed | `[ashamed]` | Deeply embarrassed; serious mistakes |
| Jealous | `[jealous]` | Envious, resentful; comparisons |
| Envious | `[envious]` | Wanting what others have; admiration with desire |
| Hopeful | `[hopeful]` | Optimistic about future; future plans |
| Optimistic | `[optimistic]` | Positive outlook; encouragement |
| Pessimistic | `[pessimistic]` | Negative outlook; warnings, doubts |
| Nostalgic | `[nostalgic]` | Longing for the past; memories, stories |
| Lonely | `[lonely]` | Isolated, alone; emotional content |
| Bored | `[bored]` | Uninterested, weary; disinterest |
| Contemptuous | `[contemptuous]` | Showing contempt; strong criticism |
| Sympathetic | `[sympathetic]` | Showing sympathy; condolences |
| Compassionate | `[compassionate]` | Showing deep care; support, help |
| Determined | `[determined]` | Resolved, decided; goals, commitments |
| Resigned | `[resigned]` | Accepting defeat; giving up, acceptance |

## Tone and delivery markers (6)

| Tone | Tag | Effect |
| --- | --- | --- |
| Hurried | `[in a hurry tone]` | Rushed, urgent |
| Shouting | `[shouting]` | Loud, calling out |
| Screaming | `[screaming]` | Very loud, panicked |
| Whispering | `[whispering]` | Very soft, secretive |
| Soft | `[soft tone]` | Gentle, quiet |
| Emphasis | `[emphasis]` | Stress the word or phrase right after it |

## Audio effects and human sounds (11)

| Effect | Tag | Suggested text after it |
| --- | --- | --- |
| Laughing | `[laughing]` | Ha, ha, ha |
| Chuckling | `[chuckling]` | Heh, heh |
| Sobbing | `[sobbing]` | Optional text |
| Crying loudly | `[crying loudly]` | Optional text |
| Sighing | `[sighing]` | sigh |
| Groaning | `[groaning]` | ugh |
| Panting | `[panting]` | huff, puff |
| Gasping | `[gasping]` | gasp |
| Yawning | `[yawning]` | yawn |
| Snoring | `[snoring]` | zzz |
| Clear throat | `[clear throat]` | ahem |

## Special effects (5)

| Effect | Tag | Effect |
| --- | --- | --- |
| Audience laughter | `[audience laughing]` | Crowd laughing sound |
| Background laughter | `[background laughter]` | Ambient laughter |
| Crowd laughter | `[crowd laughing]` | Large group laughing |
| Short pause | `[break]` | Brief pause in speech |
| Long pause | `[long-break]` | Extended pause in speech |

## Paired scoped tags

These wrap only the words inside them and are supported on `s3-pro`,
`s3-pro-free` and `drama-3`:

| Tag | Effect |
| --- | --- |
| `<whisper>...</whisper>` | Whispered delivery |
| `<emphasis>...</emphasis>` | Stress the wrapped words |
| `<soft>...</soft>` | Soft delivery |
| `<fast>...</fast>` | Faster delivery |
| `<slow>...</slow>` | Slower delivery |
| `<stress>...</stress>` | Stress the wrapped words |
| `<forceful>...</forceful>` | Forceful delivery |

## Canonical prompt and engine adapters

`core/voice_tags/` holds the canonical Fish Audio delivery vocabulary and turns
it into each engine's native markup. The model is taught the finite canonical
vocabulary in the `[Voice delivery tags]` prompt block: 49 emotions, six tone
cues, eleven human sounds, five atmosphere/pause cues, seven scoped paired tags
on eligible models, and finite intensity modifiers (`very`, `extremely`,
`really`, `deeply`, `slightly`, `a little`, `a bit`, `mildly`, `somewhat`,
`quite`).

- **Fish Audio** (`voice_tag_dialect()` returns `"fish"`) receives canonical
  bracket cues unchanged, except bracketed whisper cues (`[whispering]`,
  `[whisper]`). On `s3-pro`, `s3-pro-free` and `drama-3` the adapter rewrites
  each bracket whisper span to paired `<whisper>...</whisper>` over that span
  (through the next cue or the end of the message), because those models keep
  a leading bracketed whisper active through later emotion and soft-tone cues;
  ending the scoped span at the next cue lets normal delivery return. Scoped
  tags such as `<whisper>...</whisper>` survive unchanged on those models; on
  other Fish models bracket cues pass through and the scope markers are
  removed while their words stay.
- **Kitten TTS 2** (`"kitten"`, full `kitten-tts-2-latest` only) receives one
  leading `[emotion]` per sentence from Kitten's ten emotion values, inline
  native sound cues such as `<laugh>` and `<sigh>`, and `(((emphasis)))` for
  short emphasis spans. Mini, Nano, Pico and KittenTTS 0.8 receive plain text.
- **Everything else** receives plain text: delivery cues and scoped tags are
  stripped so brackets are not read aloud. An engine can opt into a new dialect
  by returning its dialect id from `voice_tag_dialect()`; unknown dialects fall
  back to plain text.
- Translation runs per synthesis candidate after the model actually selected is
  known, so fallback and language-override candidates each receive their own
  native markup. A failed adapter falls back to plain speech without blocking
  synthesis.

The free-form Fish directions shown below remain valid Fish reference syntax
and pass through on Fish engines. Adapters drop unlisted bracket directions on
other engines rather than inventing a mapping.

## Usage rules

- Put sentence-level emotion cues at the beginning of the sentence. A cue placed
  in the middle affects only what follows.
- Use one primary emotion per sentence, and at most three combined cues per
  sentence.
- Tone markers, sound effects and special effects can go anywhere they apply.
- Put a sound effect where the sound happens. Add text after a sound effect when
  the voice should keep speaking.
- Space out emotional changes so each one has room to land.
- Natural-language directions are accepted, e.g. `[tired, end of a long shift]`,
  `[voice rough from crying, trying to sound normal]`, `[professional broadcast
  tone]`.
- Intensity modifiers work, e.g. `[slightly sad]`, `[very excited]`,
  `[extremely angry]`.
- Do not mix conflicting emotions in one sentence. Keep brackets around every
  cue; a missing bracket turns the direction into spoken text.
- Emotion markers do not count toward token limits and add no latency.

## Examples

```text
[calm, matter of fact] The first sentence sets the opening tone.
[annoyed, clipped] The next sentence gets its own cue. [soft, apologetic] And
the third changes again.

I'm fine. Really. [shaky breath] [barely holding it together] Go on without me.

[happy] What a beautiful day! [laughing] I did not expect that.

[excited] We won! [pause] [uncertain] But now I have to present it.
```

The `[pause]` cue appears in Fish's Drama 3 examples; the canonical documented
pause tags are `[break]` and `[long-break]`.
