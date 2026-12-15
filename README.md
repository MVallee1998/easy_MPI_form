# easy_MPI_form

The two MPI forms of a business trip, filled in and signed in your browser:

- **before the trip**, the *Application for Permission of a Business Trip* (Dienstreiseantrag);
- **after the trip**, the *Reimbursement of Travel Expenses* (Reisekostenabrechnung), with
  every receipt appended, so you hand in **one PDF**. It starts from what the request says.

Runs on macOS and Linux. Everything stays on your computer.

## Install

You need **Python 3.9 or newer**, and an internet connection the first time.

- **macOS**: open Terminal and type `python3 --version`. If macOS offers to install the
  command line developer tools, accept: they include Python.
- **Linux**: Python 3 is usually there already. On Debian or Ubuntu, also run
  `sudo apt install python3-venv`.

Then, in a terminal:

```bash
git clone https://github.com/MVallee1998/easy_MPI_form.git
cd easy_MPI_form
./run.sh
```

No git? On the GitHub page, click *Code → Download ZIP*, unzip it, and run `bash run.sh`
in that folder.

The first start takes a minute: the app installs its libraries in its own folder (`.venv/`),
not system-wide. Then it opens in your browser. Next time, just run `./run.sh` again, and
press Ctrl+C in the terminal when you are done. About once a week, `./run.sh` also updates
those libraries, for their security fixes.

**The first time, add the two blank forms.** They belong to the MPI administration, so they
don't come with the app. Download the two English forms from MAX, the MPI MiS intranet:

- `2025-Dienstreiseantrag-englisch.pdf` (Application for Permission of a Business Trip)
- `2024_Reisekostenabrechnung-englisch.pdf` (Reimbursement of Travel Expenses)

and drop them on the page the app opens. A copy you have already filled in works too: the
app empties it. It refuses another version of a form (see
[When a form changes](#when-a-form-changes)), and a copy that was printed or flattened.

To update the app, run `git pull` in the folder. Your trips and signature are kept: they
are not in the app's folder (see [Privacy](#privacy)).

To share the app with a colleague, send them the GitHub link.

## Use

The app opens on your **list of trips**, latest first: one row per trip, its request on the
left and its reimbursement on the right.

- **New trip request** (top left) opens an empty request, with your name already in.
- Once a request exists, **Create the reimbursement form** appears next to it. The
  reimbursement starts from the request: name, department, cost center, destination,
  purpose, start and end of official business, and the answers about a private trip and
  third-party funding. Check them, then add your journeys and costs.
- A finished reimbursement shows a green **✓ Complete**. **Edit** reopens any form; making
  its PDF again replaces the old one. **PDF** opens it.
- **Reimbursement only** (top right) is for a trip whose request isn't in the list.

Each form is made in a few steps:

1. **Form & signature**: type straight into the form; changes are saved as you type.
   Click the signature line to sign with a pen tablet (pen pressure is used), a mouse or a
   touchpad, or upload a photo or scan of your signature (the paper background is removed).
   Your signature is saved for your next forms. Adjust its size with *Signature size − / +*
   below the form: the preview matches the PDF exactly. *Place, Date* gets today's date
   when the PDF is created.
2. **Receipts** (reimbursement only): add PDFs, photos (JPEG, PNG, HEIC from an iPhone…) or
   screenshots (paste with Ctrl+V, or ⌘V on a Mac). Caption, rotate, reorder or remove them.
3. **Create PDF**: the form is flattened (no editable fields left) and signed; a
   reimbursement is followed by its receipts, each with a bookmark. The PDF is saved in
   the folder *MPI business trips* in your Documents.

### Bring in your earlier forms

```bash
./run.sh --import ~/Documents/business-trips/
```

This adds the requests and reimbursements found in those folders (and their subfolders) to
your list. It reads forms filled in a PDF viewer and PDFs made by this app, with their
receipts. It can't read printed or scanned forms. A request and a reimbursement whose
official business starts at most a week apart are put on the same row. Forms already in
the list are skipped, so running it twice does no harm.

## Privacy

- **Nothing leaves your computer.** The app is a small web server that only accepts
  connections from your own machine (127.0.0.1).
- **Only your browser can open it.** The link the app opens contains a private key
  (`…/?key=…`), which your browser then remembers. Other users of the same computer can
  neither open your forms nor read your data and PDF folders. If the page says
  *This page needs its key*, open the link printed in the terminal. Don't share that link.
- **Your data is not in the app's folder.** Copying, zipping or committing the folder never
  hands over your signature, forms or receipts. They are kept in your own data folder:

  - macOS: `~/Library/Application Support/easy_MPI_form/`
  - Linux: `~/.local/share/easy_MPI_form/`

  and your PDFs in *MPI business trips* in your Documents. (Earlier versions kept them in
  the app's `data/` and `output/` folders; the app moves them there when it starts.)
- **Your signature is in every PDF you hand in**, as an image anyone can copy from the
  PDF. Like any pasted signature, it proves little by itself: send your PDFs only to whom
  they are for.

| In your data folder | What |
|---|---|
| `signature.png` | your saved signature (remove it from the signature dialog) |
| `profile.json` | name, address, department, cost center and place, filled in on new forms |
| `missions/<id>/` | one folder per trip: its request (`request.json`), its reimbursement (`draft.json`, `receipts/`), and where their PDFs were saved |
| `forms/` | the two blank forms you added |
| `key` | the private key of the link |

## Options

```bash
./run.sh --port 9000                  # another port (default 8765)
./run.sh --no-browser                 # only print the link
./run.sh --data DIR --output DIR      # keep your data, or your PDFs, somewhere else
./run.sh --import FOLDER_OR_PDF...    # add earlier forms to the list (see above)
```

## When a form changes

The app is made for the English forms `2025-Dienstreiseantrag-englisch.pdf` (request) and
`2024_Reisekostenabrechnung-englisch.pdf` (reimbursement). It recognises a form by its
heading, and its version by the names of its fields: if MAX has a new version of a form,
the app refuses it until it is updated for it.

Their fields are read from the PDF, but each form is also described at the top of
`formpdf.py` (`REQUEST` and `CLAIM`), and that description must be checked against a new
version: the signature position, the checkbox pairs that exclude each other, the fields
kept in your profile, the date fields. So must `claim_from_request`, which says which
request fields go where on the reimbursement. Then set the form's `download_name` and
`fields_sha`, the fingerprint of its fields:

```bash
.venv/bin/python -c "import sys, formpdf; print(formpdf.fingerprint_of(sys.argv[1]))" new-form.pdf
```

Everyone is then asked for the new form when they start the updated app.

## Problems and ideas

The app is maintained by Mathieu Vallée. Please
[open an issue](https://github.com/MVallee1998/easy_MPI_form/issues) or get in touch directly.

## License

The code is under the MIT license (see `LICENSE`). The forms it fills belong to the MPI
administration and are not part of it: each user downloads them from MAX.
