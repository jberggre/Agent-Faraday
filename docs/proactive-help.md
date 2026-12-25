# Proactive help

Faraday looks around a few times a day, finds ways to help, and shows finished drafts on the Today page before anything is used.

| Part | File |
| --- | --- |
| What it looks at (read-only) | `packages/kernel/src/suggestions/sources.ts` |
| Finding, checking and scoring ideas | `packages/kernel/src/suggestions/ideas.ts` |
| Making drafts, showing them, Use it | `packages/kernel/src/suggestions/drafts.ts` |
| The owner's files | `packages/kernel/src/suggestions/documents.ts`, with the shared rules in `packages/kernel/src/reach.ts` |
| 3D designs | `packages/kernel/src/suggestions/designPack.ts`, `shapes.ts`, `scadCheck.ts`, `previewPng.ts` |
| Timer, limits, answers | `apps/daemon/src/suggestionRoutes.ts` |
| Today card | `apps/web/src/SuggestionsCard.tsx` |

Rules kept in code, not left to the model:

- Every idea must cite facts that were really collected. A guess is dropped.
- Local model only: `gemma4:12b`, whatever Faraday's main model is, for scans, drafts and code drafts. If it is not installed, the main local model. Scans and unasked drafts never use the internet.
- Faraday only suggests until the owner turns on drafts for a kind of work (written files, code, 3D designs) on the Today card. All three start off.
- An idea that rests on a request is dropped when later work in that project already did it. A plain rule comes first: the title shares its number and more than half of its main words with that work. Then the model is asked.
- An idea is dropped when the judging pass says the owner would not understand it from the title, why and offer.
- A written draft with a hidden value, or a program that is not on this computer, is sent back once and then thrown away.
- A 3D design must fit the usual size of its kind. A model that can see describes the picture without being told what it is, and a design that does not match its listing is left out.
- Unasked work: three new ideas a day, five waiting, two drafts a day where drafts are on, 7:00 to 22:00, only when no run is active and the graphics card is quiet. The STOP switch ends it.
- Drafts live in `<dataDir>/drafts`. Code is changed in `<dataDir>/draft-work`, in a private unattended run that has every approval refused, and the result is rebuilt in a clean clone.
- Use it adds a git branch, or copies files to `~/Faraday Drafts`. It never installs, publishes, prints, sends, merges or runs anything.

To add a source, write one function that returns short facts with stable keys, and list it in `SOURCES`. Mail, calendar and photos are not read. Do not add them without the owner turning them on.

What a code draft can reach, enforced in `apps/sys/src/confine.ts` and not by the prompt:

- Its commands see the system's programs, the copy and the project's installed packages (read-only). They cannot see the home folder, other disks or other projects, and cannot reach the network, the printer, the desktop or Docker.
- The file tools refuse a path that leads out of the copy through a link. Background programs are refused.
- Without a working sandbox no command runs.
- A draft that uses all steps of a run goes on in the same copy, three runs at most. If it is still not finished, the card says what is missing and nothing is shown as ready.
- STOP ends an unasked draft or scan within about a second, also in the middle of a model call.

How the owner's files are read:

- `reach.ts` decides what may be opened. Secrets, photos and hidden folders never are. Links are not followed.
- A scan lists names and dates in the home folder and on other disks in the computer, at most 60,000 entries or 30 seconds, and rests between them. It skips program folders, copies and every folder with "backup" in its name, and looks only at the top of a code project.
- It opens up to 12 new or changed files, newest first, with three places kept for older ones. It stops when a run starts. A file is not read again until it changes.
- The local model reads each file on its own and notes at most one sentence. It must first say what kind of file it is and copy the words that show something is open. Code then drops the note when the file is finished or only for reference, when those words are not in it or are marked done, and when a date is past, more than 120 days away or not on that line. Only that sentence is kept, in `suggestions.db`. Turning off "Your files" deletes them all.
- Ideas from files are found in a pass of their own, name their file, and are never used in a web search. No model that runs online is used for any of it.

A web search is made only for a 3D design the owner asked for, never about a private project or one of their files. A settings file is read only when the computer scan named it, with its private values hidden.

Every model call here waits for its graphics card turn (`gpuTurns.ts`), so image renders go first.
