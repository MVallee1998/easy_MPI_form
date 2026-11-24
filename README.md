# easy_MPI_form

Turns an MPI travel-expense claim into **one PDF**: the filled and signed
*Reimbursement of Travel Expenses* form (page 1), followed by every receipt.

```bash
./run.sh            # opens http://127.0.0.1:8765 in your browser
```

1. **Form & signature**: type straight into the form. Click the signature line
   to sign with a Wacom pen (it reads pen pressure), a mouse, or upload a
   PNG/JPEG (the white background and stray dust specks are removed, and the
   image is cropped to the ink). The signature gets a realistic size (an ink
   area of about 4 cm², at most 1.35 cm tall) on the line. Fine-tune it with
   *Signature size − / +* below the form; the preview matches the PDF exactly. *Place, Date* is
   stamped with today's date when the PDF is created.
2. **Receipts**: add PDFs, photos (JPEG/PNG/HEIC, EXIF rotation respected) or
   screenshots (Ctrl+V) one by one. Caption, rotate, reorder or remove them.
3. **Create PDF**: the form is flattened (no editable fields left), signed, and
   followed by the receipts. Each part gets a bookmark. The PDF is saved to `output/`.

**History** lists every claim (destination, purpose, travel dates, receipts, when
its PDF was made, and whether it changed since). **Edit** reopens a claim with its
form and receipts; creating its PDF again replaces the old PDF. **New claim** starts
an empty claim (keeping your profile and signature); the previous one stays in History.

PDFs made before the history existed can be added back, form values and receipts
included: `./run.sh --import output/*.pdf` (PDFs already in the history are skipped).

Everything stays on this machine. The server only listens on 127.0.0.1.

| Path | What |
|---|---|
| `data/signature.png` | your saved signature (delete it from the signature dialog) |
| `data/profile.json` | name, address, department, cost center and place, prefilled on new claims |
| `data/claims/<id>/` | one folder per claim: form values, receipts, where its PDF was saved |
| `data/active_claim.txt` | the claim the app opens with |
| `output/` | generated PDFs |

Options: `./run.sh --template other_form.pdf --port 9000 --no-browser`.
The form-specific constants (signature position, date format, No/Yes checkbox
pairs) are at the top of `formpdf.py`.
