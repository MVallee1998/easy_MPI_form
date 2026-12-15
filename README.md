# easy_MPI_form

Fill in the MPI travel-expense form in your browser, sign it, add your receipts, and get
**one PDF** to hand in: the filled and signed *Reimbursement of Travel Expenses* form
(page 1), followed by every receipt.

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
press Ctrl+C in the terminal when you are done.

To update, run `git pull` in the folder. Your claims and signature are kept.

## Use

1. **Form & signature**: type straight into the form; changes are saved as you type.
   Click the signature line to sign with a pen tablet (pen pressure is used), a mouse or a
   touchpad, or upload a photo or scan of your signature (the paper background is removed).
   Your signature is saved for later claims. Adjust its size with *Signature size − / +*
   below the form: the preview matches the PDF exactly. *Place, Date* gets today's date
   when the PDF is created.
2. **Receipts**: add PDFs, photos (JPEG, PNG, HEIC from an iPhone…) or screenshots (paste
   with Ctrl+V, or ⌘V on a Mac). Caption, rotate, reorder or remove them.
3. **Create PDF**: the form is flattened (no editable fields left), signed, and followed by
   the receipts, each with a bookmark. The PDF is saved in `output/`.

**History** lists every claim: destination, purpose, travel dates, receipts, when its PDF
was made and whether it changed since. **Edit** reopens a claim with its form and receipts;
creating its PDF again replaces the old one. **New claim** starts an empty claim with your
name, address and signature already in; the previous one stays in History.

## Privacy

- **Nothing leaves your computer.** The app is a small web server that only accepts
  connections from your own machine (127.0.0.1).
- **Only your browser can open it.** The link the app opens contains a private key
  (`…/?key=…`), which your browser then remembers. Other users of the same computer can
  neither open your claims nor read the `data/` and `output/` folders. If the page says
  *This page needs its key*, open the link printed in the terminal. Don't share that link.
- **Your data stays out of git.** `data/` and `output/` are in `.gitignore`.

| Path | What |
|---|---|
| `data/signature.png` | your saved signature (remove it from the signature dialog) |
| `data/profile.json` | name, address, department, cost center and place, filled in on new claims |
| `data/claims/<id>/` | one folder per claim: form values, receipts, where its PDF was saved |
| `data/key` | the private key of the link |
| `output/` | the PDFs you created |

## Options

```bash
./run.sh --port 9000          # another port (default 8765)
./run.sh --no-browser         # only print the link
./run.sh --template form.pdf  # another version of the form
./run.sh --import output/*.pdf  # add PDFs made by this app to History (form and receipts are read back)
```

## When the form changes

The app is made for the 2024 English form, `2024_Reisekostenabrechnung-englisch.pdf`
(included). Its fields are read from the PDF, so a new version can be tried with
`--template`. But some things are set at the top of `formpdf.py` and must be checked
against a new form: the signature position, the date format, the No/Yes checkbox pairs and
the names of the fields kept in your profile.

## Problems and ideas

The app is maintained by Mathieu Vallée. Please
[open an issue](https://github.com/MVallee1998/easy_MPI_form/issues) or get in touch directly.

## License

The code is under the MIT license (see `LICENSE`). The form PDF belongs to the MPI
administration and is included only so the app works.
