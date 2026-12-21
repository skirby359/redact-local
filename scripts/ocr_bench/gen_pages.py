"""Synthetic test pages for the OCR comparison: car-deal style forms, fine print, a letter
and an itemization table, rendered at 300 DPI with known text, then degraded the way scans
are. Every name, address and number is made up. Writes <out>/<page>__<condition>.png and
<out>/truth.json ({page: [line, ...]})."""
from __future__ import annotations

import json
import zlib
import random
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

DPI = 300
W, H = int(8.5 * DPI), int(11 * DPI)
FONTS = Path("C:/Windows/Fonts")


def font(name: str, pt: float) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONTS / name), int(round(pt * DPI / 72)))


FIRST = ["Quentin", "Marisol", "Bartholomew", "Odalys", "Leopold", "Ysolde", "Thaddeus", "Corisande",
         "Evander", "Philippa", "Lucian", "Imogen", "Ambrose", "Rosalind", "Cassius", "Henrietta"]
LAST = ["Fakerton", "Testwell", "Nullson", "Samplerton", "Placeholt", "Mockridge", "Dummerford",
        "Fictionby", "Inventsen", "Notreal", "Specimenz", "Exampleton", "Fabrikov", "Madeupoulos"]
STREETS = ["Nowhere Ave", "Imaginary Ln", "Fictional Blvd", "Pretend St", "Hypothetical Rd", "Sample Ct"]
CITIES = ["Spokane WA 99201", "Spokane Valley WA 99216", "Cheney WA 99004", "Liberty Lake WA 99019",
          "Airway Heights WA 99001", "Deer Park WA 99006"]
DEALERS = ["Northwind Motor Sales LLC", "Gravel Creek Auto Group", "Lilac City Pre-Owned Inc",
           "Basalt Ridge Motors", "Palouse Vehicle Outlet LLC"]
MAKES = [("2019", "Ford", "F-150 XLT"), ("2021", "Ram", "1500 Big Horn"), ("2018", "Chevrolet", "Silverado LT"),
         ("2020", "Toyota", "Tacoma SR5"), ("2017", "Honda", "Accord EX-L"), ("2022", "Subaru", "Outback Limited")]

# Original contract-style sentences (written for this test, not copied from any form).
FINE = [
    "You agree to pay the Seller the Amount Financed and the Finance Charge according to the payment schedule shown above.",
    "If any payment is more than ten days late, you will pay a late charge of five percent of the unpaid installment.",
    "You may prepay all or part of the unpaid balance at any time without penalty, and any unearned finance charge will be refunded.",
    "The Seller may assign this contract and retain its right to receive a part of the Finance Charge.",
    "You give us a security interest in the vehicle and in all accessions, attachments and proceeds of the vehicle.",
    "You agree to keep the vehicle insured against loss or damage for an amount at least equal to the unpaid balance.",
    "If you default, we may demand that you pay the whole unpaid balance at once, after giving you any notice the law requires.",
    "We may repossess the vehicle peacefully, and you will remain liable for any deficiency after the sale of the vehicle.",
    "Any change to this contract must be in writing and signed by both of you and us, unless the law provides otherwise.",
    "Optional service contracts and gap waivers are not required to obtain credit and are not a factor in the credit decision.",
    "The used vehicle information you see on the window form for this vehicle is part of this contract.",
    "Information on the window form overrides any contrary provisions in the contract of sale.",
    "Either you or we may choose to have any dispute between us decided by arbitration and not in court or by jury trial.",
    "Neither you nor we will have the right to participate in a class action or class arbitration of any claim.",
    "This contract is governed by the law of the state where the Seller is located, together with applicable federal law.",
    "You authorize the Seller to obtain credit reports and to verify your employment, income and residence.",
    "The odometer reading shown above reflects the actual mileage of the vehicle unless the box below is checked.",
    "Title and registration fees are paid to public officials and are not retained by the Seller.",
    "A documentary service fee is not an official fee and is not required by law, but may be charged for preparing documents.",
    "You confirm that you received a completely filled-in copy of this contract before you signed it.",
    "Payments received after four o'clock in the afternoon will be credited on the next business day.",
    "If the vehicle is a total loss, insurance proceeds will be applied first to the unpaid balance of this contract.",
    "Notice: any holder of this consumer credit contract is subject to all claims and defenses which the debtor could assert against the seller.",
    "Recovery hereunder by the debtor shall not exceed amounts paid by the debtor hereunder.",
]

LABELS = [
    "BUYER (NAME AND ADDRESS)", "CO-BUYER (NAME AND ADDRESS)", "SELLER-CREDITOR (NAME AND ADDRESS)",
    "DATE OF BIRTH", "DRIVER'S LICENSE NO.", "VEHICLE IDENTIFICATION NUMBER", "YEAR", "MAKE", "MODEL",
    "ODOMETER", "STOCK NO.", "SALESPERSON", "CASH PRICE", "DOWN PAYMENT", "AMOUNT FINANCED",
    "FINANCE CHARGE", "ANNUAL PERCENTAGE RATE", "TOTAL OF PAYMENTS", "TOTAL SALE PRICE",
    "NUMBER OF PAYMENTS", "AMOUNT OF PAYMENTS", "WHEN PAYMENTS ARE DUE", "HOME PHONE", "CELL PHONE",
    "EMPLOYER", "EMAIL", "TRADE-IN ALLOWANCE", "PAYOFF MADE BY SELLER", "NET TRADE-IN",
]


class Page:
    def __init__(self):
        self.img = Image.new("L", (W, H), 255)
        self.d = ImageDraw.Draw(self.img)
        self.lines: list[str] = []

    def text(self, x, y, s, f, keep=True):
        self.d.text((x, y), s, font=f, fill=0)
        if keep:
            self.lines.append(s)
        return self.d.textbbox((x, y), s, font=f)

    def wrap(self, x, y, width, para, f, gap=1.15):
        words, line = para.split(), ""
        lh = int(f.size * gap)
        for w in words:
            trial = (line + " " + w).strip()
            if self.d.textlength(trial, font=f) > width and line:
                self.text(x, y, line, f)
                y += lh
                line = w
            else:
                line = trial
        if line:
            self.text(x, y, line, f)
            y += lh
        return y


def money(rng):
    return f"${rng.randint(150, 48000):,}.{rng.randint(0, 99):02d}"


def person(rng):
    return f"{rng.choice(FIRST)} {rng.choice(LAST)}"


def address(rng):
    return f"{rng.randint(100, 98999)} {rng.choice(STREETS)}"


def vin(rng):
    chars = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"
    return "".join(rng.choice(chars) for _ in range(17))


def value_for(label, rng):
    if "NAME AND ADDRESS" in label:
        who = rng.choice(DEALERS) if label.startswith("SELLER") else person(rng)
        return [who, address(rng), rng.choice(CITIES)]
    if label == "DATE OF BIRTH" or label == "WHEN PAYMENTS ARE DUE":
        return [f"{rng.randint(1, 12):02d}/{rng.randint(1, 28):02d}/{rng.randint(1955, 2004)}"]
    if label.startswith("DRIVER"):
        return [f"WDL{vin(rng)[:9]}"]
    if label.startswith("VEHICLE"):
        return [vin(rng)]
    if label in ("YEAR", "MAKE", "MODEL"):
        y, mk, md = rng.choice(MAKES)
        return [{"YEAR": y, "MAKE": mk, "MODEL": md}[label]]
    if label == "ODOMETER":
        return [f"{rng.randint(8000, 190000):,}"]
    if label == "STOCK NO.":
        return [f"P{rng.randint(1000, 9999)}A"]
    if label in ("SALESPERSON", "EMPLOYER"):
        return [person(rng) if label == "SALESPERSON" else rng.choice(DEALERS).replace("Motor", "Freight")]
    if "PHONE" in label:
        return [f"(509) {rng.randint(200, 999)}-{rng.randint(1000, 9999)}"]
    if label == "EMAIL":
        return [f"{rng.choice(FIRST).lower()}.{rng.choice(LAST).lower()}@example.com"]
    if label == "ANNUAL PERCENTAGE RATE":
        return [f"{rng.randint(4, 24)}.{rng.randint(0, 99):02d} %"]
    if label == "NUMBER OF PAYMENTS":
        return [str(rng.choice([36, 48, 60, 72, 84]))]
    return [money(rng)]


def form_page(seed: int, label_font="ARIALNB.TTF", label_pt=6.5, value_font="cour.ttf", value_pt=10,
              fine_font="ARIALN.TTF", fine_pt=6.0) -> Page:
    rng = random.Random(seed)
    p = Page()
    p.text(150, 110, "RETAIL INSTALLMENT SALE CONTRACT - SIMPLE FINANCE CHARGE", font("arialbd.ttf", 13))
    p.text(150, 185, f"Contract No. {rng.randint(100000, 999999)}   Dealer No. {rng.randint(1000, 9999)}", font("arial.ttf", 8))
    lf, vf = font(label_font, label_pt), font(value_font, value_pt)
    x0, y, right = 150, 260, W - 150
    labels = LABELS[:]
    rng.shuffle(labels)
    labels = sorted(labels[:18], key=lambda s: "NAME AND ADDRESS" not in s)
    row: list[str] = []
    cols = 3
    colw = (right - x0) // cols
    i = 0
    while i < len(labels):
        lab = labels[i]
        span = 3 if "NAME AND ADDRESS" in lab else 1
        if span == 3:
            vals = value_for(lab, rng)
            h = int(lf.size * 1.6) + len(vals) * int(vf.size * 1.25) + 20
            p.d.rectangle([x0, y, right, y + h], outline=0, width=3)
            p.text(x0 + 12, y + 8, lab, lf)
            yy = y + 8 + int(lf.size * 1.6)
            for v in vals:
                p.text(x0 + 30, yy, v, vf)
                yy += int(vf.size * 1.25)
            y += h
            i += 1
            continue
        group = labels[i:i + cols]
        h = int(lf.size * 1.6) + int(vf.size * 1.25) + 24
        for c, lab in enumerate(group):
            cx = x0 + c * colw
            p.d.rectangle([cx, y, cx + colw, y + h], outline=0, width=3)
            p.text(cx + 12, y + 8, lab, lf)
            p.text(cx + 30, y + 8 + int(lf.size * 1.6), value_for(lab, rng)[0], vf)
        y += h
        i += len(group)
    y += 40
    ff = font(fine_font, fine_pt)
    sentences = FINE[:]
    rng.shuffle(sentences)
    for k in range(0, 12, 3):
        y = p.wrap(x0, y, right - x0, " ".join(sentences[k:k + 3]), ff) + 12
    y += 30
    p.text(x0, y, "Buyer Signature X ________________________", font("arial.ttf", 8))
    p.text(x0 + 1150, y, "Co-Buyer Signature X ____________________", font("arial.ttf", 8))
    return p


def fine_print_page(seed: int, pt=6.0, face="ARIALN.TTF") -> Page:
    rng = random.Random(seed)
    p = Page()
    p.text(150, 110, "ADDITIONAL TERMS OF THE SALE CONTRACT", font("arialbd.ttf", 9))
    f = font(face, pt)
    colgap = 60
    colw = (W - 300 - colgap) // 2
    for col in range(2):
        x, y = 150 + col * (colw + colgap), 200
        while y < H - 400:
            s = FINE[:]
            rng.shuffle(s)
            heading = rng.choice(["PAYMENTS.", "DEFAULT.", "INSURANCE.", "ARBITRATION.", "WARRANTIES.", "SECURITY."])
            y = p.wrap(x, y, colw, heading + " " + " ".join(s[:3]), f) + int(f.size * 0.6)
    return p


def letter_page(seed: int) -> Page:
    rng = random.Random(seed)
    p = Page()
    f = font("times.ttf", 11)
    p.text(150, 150, rng.choice(DEALERS), font("timesbd.ttf", 14))
    p.text(150, 230, f"{address(rng)}, {rng.choice(CITIES)}", f)
    p.text(150, 330, f"December {rng.randint(1, 28)}, 2026", f)
    who = person(rng)
    y = 430
    for line in (who, address(rng), rng.choice(CITIES)):
        p.text(150, y, line, f)
        y += 55
    y += 50
    p.text(150, y, f"Re: Vehicle Identification Number {vin(rng)}", f)
    y += 100
    p.text(150, y, f"Dear {who.split()[0]} {who.split()[1]}:", f)
    y += 90
    for k in range(5):
        s = FINE[:]
        rng.shuffle(s)
        y = p.wrap(150, y, W - 300, " ".join(s[:3]), f, gap=1.3) + 40
    p.text(150, y + 40, "Sincerely,", f)
    p.text(150, y + 200, person(rng), f)
    p.text(150, y + 255, "Finance Manager", f)
    return p


def table_page(seed: int) -> Page:
    rng = random.Random(seed)
    p = Page()
    p.text(150, 110, "ITEMIZATION OF AMOUNT FINANCED", font("arialbd.ttf", 11))
    f = font("arial.ttf", 8)
    items = ["Cash Price (including sales tax)", "Total Downpayment", "Gross Trade-In", "Payoff Made By Seller",
             "Net Trade-In", "Cash", "Other Rebate", "Unpaid Balance of Cash Price", "Paid to Public Officials",
             "Government Taxes Not Included in Cash Price", "Optional Service Contract Paid to Provider",
             "Optional Gap Waiver Paid to Seller", "Documentary Service Fee", "Vehicle Theft Deterrent",
             "Electronic Vehicle Registration Fee", "Prior Credit or Lease Balance", "Amount Financed",
             "Finance Charge", "Total of Payments", "Total Sale Price"]
    y = 230
    for it in items:
        label = f"{it} {'.' * rng.randint(18, 40)}"
        p.text(180, y, it, f)
        p.text(180 + int(p.d.textlength(it + " ", font=f)), y, "." * rng.randint(20, 45), f, keep=False)
        p.text(1900, y, money(rng), f)
        y += 62
    y += 60
    p.text(180, y, f"Salesperson: {person(rng)}    Sales Manager: {person(rng)}", f)
    y += 70
    p.text(180, y, f"Lienholder: {rng.choice(DEALERS)} Acceptance Corp, PO Box {rng.randint(1000, 99999)}", f)
    return p


# ── degradations ──

def resample(img: Image.Image, dpi: int) -> Image.Image:
    """Scanned at ``dpi``, then rendered back at 300 DPI as a PDF page would be."""
    small = img.resize((W * dpi // DPI, H * dpi // DPI), Image.Resampling.BOX)
    return small.resize((W, H), Image.Resampling.BILINEAR)


def noise(img, rng, sigma):
    a = np.asarray(img).astype(np.float32)
    a += rng.normal(0, sigma, a.shape)
    return Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))


def jpeg(img, q):
    import io
    b = io.BytesIO()
    img.save(b, "JPEG", quality=q)
    return Image.open(io.BytesIO(b.getvalue())).convert("L")


def faint(img, ink=150, paper=238):
    a = np.asarray(img).astype(np.float32) / 255.0
    return Image.fromarray((ink + (paper - ink) * a).astype(np.uint8))


def rotate(img, deg):
    return img.rotate(deg, resample=Image.Resampling.BICUBIC, fillcolor=255, expand=False)


def binarize_fax(img):
    small = img.resize((W * 200 // DPI, H * 100 // DPI), Image.Resampling.BOX)
    bw = small.point(lambda v: 0 if v < 150 else 255)
    return bw.resize((W, H), Image.Resampling.NEAREST)


CONDITIONS = {
    "clean300": lambda im, r: im,
    "scan200": lambda im, r: resample(im, 200),
    "scan150": lambda im, r: resample(im, 150),
    "scan100": lambda im, r: resample(im, 100),
    "blur": lambda im, r: im.filter(ImageFilter.GaussianBlur(2.0)),
    "skew2": lambda im, r: rotate(resample(im, 200), 2.0),
    "faint": lambda im, r: noise(faint(resample(im, 200)), r, 6),
    "fax": lambda im, r: binarize_fax(im),
    "phone": lambda im, r: jpeg(noise(rotate(resample(im, 150).filter(ImageFilter.GaussianBlur(0.8)), -1.0), r, 8), 35),
}


def main():
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    pages = {
        "form1": form_page(1),
        "form2": form_page(2, label_font="arialbd.ttf", label_pt=6.0, value_font="arial.ttf", value_pt=9, fine_pt=5.5),
        "form3": form_page(3, label_font="calibrib.ttf", label_pt=7.0, value_font="calibri.ttf", value_pt=10,
                           fine_font="calibri.ttf", fine_pt=6.5),
        "fine1": fine_print_page(4),
        "fine2": fine_print_page(5, pt=7.0, face="times.ttf"),
        "letter": letter_page(6),
        "table": table_page(7),
    }
    truth = {}
    for name, p in pages.items():
        truth[name] = p.lines
        for cname, fn in CONDITIONS.items():
            rng = np.random.default_rng(zlib.crc32(f"{name}|{cname}".encode()))
            fn(p.img, rng).convert("RGB").save(out / f"{name}__{cname}.png")
    (out / "truth.json").write_text(json.dumps(truth, indent=1), encoding="utf-8")
    print(f"{len(pages)} pages x {len(CONDITIONS)} conditions -> {out}")


if __name__ == "__main__":
    main()
