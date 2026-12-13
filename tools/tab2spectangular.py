#!/usr/bin/env python3
"""Convert spectra in three-column tables (wavelength [A], flux, error) into the ASCII input
of Spectangular.

Spectangular reads per spectrum a file <prefix><index><ext> with two columns,
log10(lambda) and flux, all spectra on one common grid that is equidistant in log10(lambda)
(constant step in km/s). This script

  * reads the tables: ASCII (e.g. STELLA/SES "...botzfxsEcdtab.txt") or FITS binary tables
    (e.g. PEPSI "*.avr" / "*.fits" with the columns Arg, Fun, Var, Mask; see below),
  * cuts them to a common wavelength range (optionally --wmin/--wmax),
  * puts all of them on one common log10(lambda) grid: cubic spline for steps up to 1.5
    times the original pixel, flux-conserving averaging for coarser steps (--step-kms);
    or on the grid of an existing spectrum (--grid-from), so that new spectra can be added
    to an existing data set,
  * writes <prefix>0<ext>, <prefix>1<ext>, ... (index from --first),
  * writes <prefix>snr.txt: S/N per output pixel for each spectrum (median of flux/error in
    the range), usable as S/N file ("Weight by S/N", Model tab),
  * writes <prefix>files.txt: index, source file and S/N, as the order for the times file
    and the RV file,
  * with --times: writes <prefix>times.dat, the times of the spectra written (same order).

Sorting into stars (--classes): a file with one line "index class" per input spectrum
(index = position of the table in the sorted input, from 0, = row of the times file; class
A, B or reject; '#' comments). The spectra of class A are written with --prefix-a from
--first-a, those of class B with --prefix-b from --first-b, each with its own S/N, files
and times file; rejected and unclassified spectra are left out (and listed). Example for a
series in which the telescope partly observed the wrong component:

  python3 tab2spectangular.py "raw/*_botzfxsEcdtab.txt" -o itri_split \\
          --classes 6TriB_classes.txt --times 6Tri_b_HJD_times.dat \\
          --prefix-a 6_Tri_A_m_ --first-a 44 --prefix-b 6_Tri_B_m_ --first-b 0 \\
          --wmin 4500 --wmax 7500

Spectangular settings afterwards (Data tab): Path = output folder, Prefix = --prefix,
Extension = --ext, format ASCII, first/last spectrum = the indices written. The times of
observation are not in the tables: give them with --times (one line per input table, in the
sorted order) or take them from the FITS headers or the observing log. Barycentric
correction: Tools -> Barycentric correction in Spectangular (on the files written here).

Example:
  python3 tab2spectangular.py "raw/*_botzfxsEcdtab.txt" -o itri_6400 --prefix itri_ \\
          --wmin 6400 --wmax 6500

FITS tables (needs astropy): recognised by the extension (.fits .fit .fts .avr .sxs .nor) or by the
file header. The first table extension with a wavelength and a flux column is used (--fits-hdu
to choose another one). The columns are found by name, or given with --fits-wave, --fits-flux,
--fits-error:
  wavelength  Arg, WAVE, WAVELENGTH, LAMBDA, WAVELEN       (unit Angstrom; --wave-unit nm|um)
  flux        Fun, FLUX, FLUX_NORM, FLUXNORM, SPEC
  error       Err, ERROR, SIGMA, FLUXERR, ERRFLUX (an error), or
              Var, VARIANCE, VAR (a variance; the error is its square root)
  mask        Mask, FLAG, QUALITY (nonzero / True = bad pixel, left out; --no-mask: ignore it)
Spectra with a wavelength in a header keyword only are not supported.
The header of each FITS file is read: --times-from-header [KEY] writes <prefix>times.dat from a
header keyword (default HJD-OBS; JD-OBS, MJD-OBS are others) and <prefix>headers.txt lists the keywords
of --header-keys per spectrum (default: OBJECT DATE-OBS UT-OBS EXPTIME JD-OBS HJD-OBS SNR
AIRMASS BARYVEL HELIVEL RADVEL), e.g. to check the barycentric correction. Whether the
wavelengths of a pipeline are barycentric or not is not stated in all headers: use the
telluric check of Tools -> Barycentric correction in Spectangular.

Example (PEPSI, one spectrum or a series, a range of 100 A):
  python3 tab2spectangular.py "pepsib.*.avr" -o capella --prefix cap_ --wmin 5150 --wmax 5250 \\
          --times-from-header

Spectra with different wavelength ranges (e.g. several cross-disperser settings or arms): without
--common the script stops with the table of the ranges if there is no range common to all
spectra. With --common it takes the spectra that cover the range, and lists the others
(<prefix>skipped.txt):
  * with --wmin and --wmax: all spectra that cover this whole range;
  * otherwise: the group of spectra with a common range (at least --min-overlap A, default 20 A)
    for which the number of spectra times the width of the range is largest.
Run the script again with another --wmin/--wmax to write the other groups (other --prefix).
With --groups all groups are written, one after the other: the largest group first, then the
largest of the rest, and so on (groups of at least --min-overlap A). The wavelength range of
the group is part of the file names, e.g. <prefix>4772-5439_0.txt, <prefix>4772-5439_snr.txt,
<prefix>4772-5439_times.dat; with --wmin/--wmax the range is limited to it (groups outside are
left out). Spectra that fit into no group are listed. Every group starts at index --first.
With --by-object [KEY] the spectra of different objects (header keyword OBJECT, or KEY) are
written separately, the object name in the file names (<prefix><object>_...); combined with
--groups also the ranges: <prefix><object>_<from>-<to>_. Spectra of different stars in one
folder are thus never mixed.
--list-ranges only prints the wavelength range of every input spectrum and stops.

Only numpy is needed (astropy for FITS tables); scipy is used for the spline if it is installed.
"""

import argparse
import glob
import os
import sys

import numpy as np

C_KMS = 299792.458


FITS_EXT = (".fits", ".fit", ".fts", ".avr", ".sxs", ".nor", ".fits.gz")
WAVE_NAMES = ("ARG", "WAVE", "WAVELENGTH", "LAMBDA", "WAVELEN", "WL")
FLUX_NAMES = ("FUN", "FLUX", "FLUX_NORM", "FLUXNORM", "SPEC", "NORMFLUX")
ERR_NAMES = ("ERR", "ERROR", "SIGMA", "FLUXERR", "ERRFLUX", "FLUX_ERR", "ERR_FLUX")
VAR_NAMES = ("VAR", "VARIANCE", "FLUXVAR")
MASK_NAMES = ("MASK", "FLAG", "FLAGS", "QUALITY", "DQ")
HEADERS = {}                      # path -> FITS primary header (for times and keywords)
OPT = argparse.Namespace(fits_hdu=None, fits_wave=None, fits_flux=None, fits_error=None,
                         wave_unit="A", no_mask=False)


def is_fits(path):
    if path.lower().endswith(FITS_EXT):
        return True
    try:
        with open(path, "rb") as fh:
            return fh.read(9) == b"SIMPLE  ="
    except OSError:
        return False


def pick(names, want, given=None):
    """Column of a FITS table: the given name or the first of the usual names."""
    up = {n.upper(): n for n in names}
    if given:
        if given.upper() not in up:
            raise ValueError(f"column '{given}' not found (columns: {', '.join(names)})")
        return up[given.upper()]
    for w in want:
        if w in up:
            return up[w]
    return None


def read_fits_table(path):
    """Wavelength, flux, error from a FITS binary table; bad pixels (mask) removed."""
    try:
        from astropy.io import fits
    except ImportError:
        raise ValueError(f"{path}: reading FITS tables needs astropy (pip install astropy)")
    with fits.open(path) as hl:
        HEADERS[path] = hl[0].header.copy()
        cands = [hl[OPT.fits_hdu]] if OPT.fits_hdu is not None else \
            [h for h in hl[1:] if isinstance(h, (fits.BinTableHDU, fits.TableHDU))]
        for h in cands:
            if h.data is None:
                continue
            names = list(h.columns.names)
            cw = pick(names, WAVE_NAMES, OPT.fits_wave)
            cf = pick(names, FLUX_NAMES, OPT.fits_flux)
            if cw is None or cf is None:
                continue
            ce = pick(names, ERR_NAMES, OPT.fits_error)
            cv = pick(names, VAR_NAMES) if ce is None and not OPT.fits_error else None
            cm = None if OPT.no_mask else pick(names, MASK_NAMES)
            d = h.data
            w = np.asarray(d[cw], float).ravel()
            f = np.asarray(d[cf], float).ravel()
            if ce is not None:
                e = np.asarray(d[ce], float).ravel()
            elif cv is not None:
                with np.errstate(invalid="ignore"):
                    e = np.sqrt(np.asarray(d[cv], float).ravel())
            else:
                e = np.full_like(f, np.nan)
            if cm is not None:
                bad = np.asarray(d[cm]).ravel() != 0
                w, f, e = w[~bad], f[~bad], e[~bad]
            w = w * {"A": 1.0, "nm": 10.0, "um": 1e4}[OPT.wave_unit]
            return w, f, e
    raise ValueError(f"{path}: no table with a wavelength and a flux column found "
                     f"(columns are looked for by name; use --fits-wave/--fits-flux)")


def read_table(path):
    """Columns wavelength, flux, error (error optional). Lines with '#' and non-finite values
    are skipped; the wavelengths are sorted and duplicates removed. FITS tables: see above."""
    if is_fits(path):
        w, f, e = read_fits_table(path)
        d = np.column_stack([w, f, e])
    else:
        d = np.genfromtxt(path, comments="#", invalid_raise=False)
    if d.ndim != 2 or d.shape[1] < 2:
        raise ValueError(f"{path}: need at least two columns (wavelength, flux)")
    w, f = d[:, 0], d[:, 1]
    e = d[:, 2] if d.shape[1] >= 3 else np.full_like(f, np.nan)
    ok = np.isfinite(w) & np.isfinite(f) & (w > 0)
    w, f, e = w[ok], f[ok], e[ok]
    order = np.argsort(w, kind="stable")
    w, f, e = w[order], f[order], e[order]
    keep = np.concatenate(([True], np.diff(w) > 0))
    w, f, e = w[keep], f[keep], e[keep]
    if len(w) < 10:
        raise ValueError(f"{path}: fewer than 10 valid pixels")
    if w[0] < 100.0:
        raise ValueError(f"{path}: first column must be the wavelength in Angstrom")
    return w, f, e


def spline(x, y, xi):
    try:
        from scipy.interpolate import CubicSpline
        return CubicSpline(x, y, bc_type="natural")(xi)
    except ImportError:
        return natural_spline(x, y, xi)


def natural_spline(x, y, xi):
    """Natural cubic spline (as in Spectangular), without scipy."""
    n = len(x)
    h = np.diff(x)
    a = h[:-1] / 6.0
    b = (h[:-1] + h[1:]) / 3.0
    c = h[1:] / 6.0
    r = np.diff(y[1:]) / h[1:] - np.diff(y[:-1]) / h[:-1]
    m = np.zeros(n)
    cp = np.zeros(n - 2)
    dp = np.zeros(n - 2)
    for i in range(n - 2):                       # Thomas algorithm
        den = b[i] - (a[i] * cp[i - 1] if i > 0 else 0.0)
        cp[i] = c[i] / den
        dp[i] = (r[i] - (a[i] * dp[i - 1] if i > 0 else 0.0)) / den
    for i in range(n - 3, -1, -1):
        m[i + 1] = dp[i] - (cp[i] * m[i + 2] if i < n - 3 else 0.0)
    k = np.clip(np.searchsorted(x, xi) - 1, 0, n - 2)
    hk = x[k + 1] - x[k]
    A = (x[k + 1] - xi) / hk
    B = (xi - x[k]) / hk
    return A * y[k] + B * y[k + 1] + ((A ** 3 - A) * m[k] + (B ** 3 - B) * m[k + 1]) * hk ** 2 / 6.0


def rebin(x, y, edges):
    """Flux-conserving mean over the bins [edges[i], edges[i+1]] of the piecewise linear
    function through (x, y)."""
    cum = np.concatenate(([0.0], np.cumsum(0.5 * (y[1:] + y[:-1]) * np.diff(x))))

    def integral(t):
        k = np.clip(np.searchsorted(x, t) - 1, 0, len(x) - 2)
        dt = t - x[k]
        slope = (y[k + 1] - y[k]) / (x[k + 1] - x[k])
        return cum[k] + y[k] * dt + 0.5 * slope * dt ** 2

    I = integral(edges)
    return np.diff(I) / np.diff(edges)


def native_step_kms(w):
    return float(np.median(np.diff(w) / w[:-1]) * C_KMS)


def read_classes(path):
    """index -> 'A', 'B' or 'reject'"""
    cls = {}
    with open(path) as fh:
        for no, line in enumerate(fh, 1):
            s = line.split("#", 1)[0].split()
            if not s:
                continue
            if len(s) < 2:
                sys.exit(f"Error: {path}, line {no}: need 'index class'.")
            try:
                i = int(s[0])
            except ValueError:
                sys.exit(f"Error: {path}, line {no}: index '{s[0]}' is not an integer.")
            c = s[1].upper() if s[1].upper() in ("A", "B") else s[1].lower()
            if c not in ("A", "B", "reject"):
                sys.exit(f"Error: {path}, line {no}: class '{s[1]}' (A, B or reject).")
            if i in cls:
                sys.exit(f"Error: {path}, line {no}: index {i} given twice.")
            cls[i] = c
    return cls


def read_header_only(path):
    try:
        from astropy.io import fits
    except ImportError:
        raise ValueError("reading FITS headers needs astropy (pip install astropy)")
    with fits.open(path) as hl:
        HEADERS[path] = hl[0].header.copy()


def write_headers(spectra, outdir, prefix, first, keys):
    """<prefix>headers.txt: index, source file and the header keywords per spectrum."""
    if not any(p in HEADERS for _, p, *_ in spectra):
        return
    with open(os.path.join(outdir, f"{prefix}headers.txt"), "w") as fh:
        fh.write("# index\tsource file\t" + "\t".join(keys) + "\n")
        for k, (i, p, *_r) in enumerate(spectra):
            h = HEADERS.get(p, {})
            fh.write(f"{first + k}\t{os.path.basename(p)}\t"
                     + "\t".join(str(h[key]) if key in h else "-" for key in keys) + "\n")


def read_times(path):
    t = []
    with open(path) as fh:
        for line in fh:
            s = line.split("#", 1)[0].split()
            if s:
                t.append(s[0])          # kept as written (no loss of digits)
    return t


def range_table(spectra):
    def obj(p):
        o = HEADERS.get(p, {}).get("OBJECT")
        return f"  [{o}]" if o else ""
    return "\n".join(f"  input {i:3d}  {os.path.basename(p)}: {w[0]:.3f} - {w[-1]:.3f} A{obj(p)}"
                      for i, p, w, f, e in spectra)


def select_common(spectra, args, label=""):
    """Spectra that cover the requested range (--wmin/--wmax), or the largest group with a
    common range of at least --min-overlap A. Returns (selected, skipped)."""
    starts = np.array([s[2][0] for s in spectra])
    ends = np.array([s[2][-1] for s in spectra])
    if args.wmin is not None and args.wmax is not None:
        ok = (starts <= args.wmin) & (ends >= args.wmax)
    else:
        best = (0.0, 0, None)
        for lo in starts:
            for hi in ends:
                if hi - lo < args.min_overlap:
                    continue
                n = int(np.sum((starts <= lo) & (ends >= hi)))
                if (n * (hi - lo), n) > best[:2]:
                    best = (n * (hi - lo), n, (lo, hi))
        if best[2] is None:
            sys.exit(f"Error: {label}no group of spectra with a common range of at least "
                     f"{args.min_overlap:g} A.\n" + range_table(spectra))
        lo, hi = best[2]
        ok = (starts <= lo) & (ends >= hi)
    sel = [s for s, o in zip(spectra, ok) if o]
    skip = [s for s, o in zip(spectra, ok) if not o]
    if not sel:
        sys.exit(f"Error: {label}no spectrum covers the range.\n" + range_table(spectra))
    return sel, skip


def split_groups(spectra, args):
    """Groups of spectra with a common range (largest first); rest = spectra without a group."""
    rest = list(spectra)
    groups = []
    while rest:
        try:
            sel, skip = select_common(rest, argparse.Namespace(wmin=None, wmax=None,
                                      min_overlap=args.min_overlap), "")
        except SystemExit:
            break
        groups.append(sel)
        rest = skip
    return groups, rest


def safe_name(text):
    out = "".join(c if c.isalnum() else "_" for c in str(text).strip())
    return "_".join(x for x in out.split("_") if x) or "unknown"


def split_objects(spectra, key):
    """[(name, spectra)] by the value of a FITS header keyword (default OBJECT), in the order of
    the first appearance."""
    sets = {}
    for sp in spectra:
        h = HEADERS.get(sp[1])
        if h is None or key not in h:
            sys.exit(f"Error: {sp[1]}: no FITS header keyword {key} (needed by --by-object).")
        sets.setdefault(safe_name(h[key]), []).append(sp)
    return list(sets.items())


def write_groups(spectra, prefix, args, times):
    """All groups of spectra with a common range, the range in the file names."""
    groups, rest = split_groups(spectra, args)
    done = 0
    for k, g in enumerate(groups, 1):
        lo = max(s[2][0] for s in g)
        hi = min(s[2][-1] for s in g)
        if args.wmin is not None:
            lo = max(lo, args.wmin)
        if args.wmax is not None:
            hi = min(hi, args.wmax)
        lo, hi = float(np.ceil(lo)), float(np.floor(hi))
        if hi - lo < args.min_overlap:
            print(f"\nGroup {k} (inputs {[s[0] for s in g]}): left out, range inside "
                  f"--wmin/--wmax shorter than {args.min_overlap:g} A.")
            continue
        ga = argparse.Namespace(**vars(args))
        ga.wmin, ga.wmax, ga.common = lo, hi, False
        tag = f"{lo:.0f}-{hi:.0f}"
        print(f"\nGroup {k}: {tag} A, {len(g)} spectra (inputs {[s[0] for s in g]}):")
        write_set(g, args.outdir, f"{prefix}{tag}_", args.ext, args.first, ga, times, label=f"[{tag}] ")
        done += len(g)
    if rest:
        print(f"\nNot in any group: inputs {[s[0] for s in rest]}.")
    print(f"\n{done} of {len(spectra)} spectra written in {len(groups)} group(s).")


def write_set(spectra, outdir, prefix, ext, first, args, times=None, label=""):
    if args.common and not args.grid_from:
        spectra, skipped = select_common(spectra, args, label)
        if skipped:
            print(f"{label}Left out (not covering the common range): "
                  + ", ".join(str(s[0]) for s in skipped))
            os.makedirs(outdir, exist_ok=True)
            with open(os.path.join(outdir, f"{prefix}skipped.txt"), "w") as fh:
                fh.write("# input index\tsource file\trange [A]\n")
                for i, p, w, f, e in skipped:
                    fh.write(f"{i}\t{os.path.basename(p)}\t{w[0]:.3f}-{w[-1]:.3f}\n")
    """Common grid, spectra, S/N, files and (optionally) times file of one set.
    spectra: list of (input index, path, w, f, e)."""
    if times is not None:
        missing = [s[0] for s in spectra if s[0] >= len(times)]
        if missing:
            sys.exit(f"Error: {label}no time for input {missing} in the times file.")
    if args.grid_from:
        g = np.loadtxt(args.grid_from, usecols=0)
        grid = g if g[0] < 10 else np.log10(g)
        lo, hi = 10 ** grid[0], 10 ** grid[-1]
        for i, p, w, f, e in spectra:
            if w[0] > lo or w[-1] < hi:
                sys.exit(f"Error: {p}: {w[0]:.2f}-{w[-1]:.2f} A does not cover the grid of "
                         f"{args.grid_from} ({lo:.2f}-{hi:.2f} A).")
        dlog = float(np.median(np.diff(grid)))
        step_kms = (10 ** dlog - 1) * C_KMS
        steps = [native_step_kms(w[(w >= lo) & (w <= hi)]) for _, _, w, _, _ in spectra]
    else:
        lo = max(s[2][0] for s in spectra)
        hi = min(s[2][-1] for s in spectra)
        if args.wmin is not None:
            lo = max(lo, args.wmin)
        if args.wmax is not None:
            hi = min(hi, args.wmax)
        if not hi > lo:
            sys.exit(f"Error: {label}no common wavelength range ({lo:.3f} >= {hi:.3f} A). The input "
                     f"spectra have these ranges:\n{range_table(spectra)}\nUse --common to take the "
                     "spectra that share a range (with --wmin/--wmax: those covering it).")
        steps = []
        for i, p, w, f, e in spectra:
            m = (w >= lo) & (w <= hi)
            if m.sum() < args.min_pixels:
                sys.exit(f"Error: {p}: fewer than {args.min_pixels} pixels in {lo:.2f}-{hi:.2f} A.")
            steps.append(native_step_kms(w[m]))
        step_kms = args.step_kms if args.step_kms > 0 else min(steps)
        dlog = np.log10(1.0 + step_kms / C_KMS)
        l0, l1 = np.log10(lo), np.log10(hi)
        n = int(np.floor((l1 - l0) / dlog * (1 + 1e-12))) + 1
        if n < args.min_pixels:
            sys.exit(f"Error: {label}only {n} pixels on the grid.")
        grid = l0 + dlog * np.arange(n)
    lam = 10.0 ** grid

    os.makedirs(outdir, exist_ok=True)
    rows, snr = [], []
    for k, ((i, p, w, f, e), st) in enumerate(zip(spectra, steps)):
        idx = first + k
        ratio = step_kms / st
        if ratio <= 1.5:
            flux = spline(w, f, lam)
            method = "spline"
        else:
            half = 0.5 * dlog
            edges = 10.0 ** np.concatenate(([grid[0] - half], grid + half))
            edges = np.clip(edges, w[0], w[-1])
            flux = rebin(w, f, edges)
            method = "rebinned"
        # S/N per output pixel: median of flux/error in the range (pixels with error <= 0,
        # e.g. saturated telluric lines, ignored); averaging over 'ratio' pixels raises it
        m = (w >= lo) & (w <= hi) & np.isfinite(e) & (e > 0)
        s = float(np.median(f[m] / e[m])) * np.sqrt(max(1.0, ratio)) if m.sum() > 0 else float("nan")
        snr.append(s)
        out = os.path.join(outdir, f"{prefix}{idx}{ext}")
        np.savetxt(out, np.column_stack([grid, flux]), fmt=["%.12f", "%.8g"], delimiter="\t")
        rows.append((idx, i, os.path.basename(p), s, method))
        print(f"{label}{idx:4d}  <- input {i:3d}  {os.path.basename(p)}  S/N {s:7.1f}  ({method}, original {st:.3f} km/s)")

    write_headers(spectra, outdir, prefix, first, args.header_keys.split())
    with open(os.path.join(outdir, f"{prefix}files.txt"), "w") as fh:
        fh.write("# index\tinput index\tsource file\tS/N per pixel\tmethod\n")
        for r in rows:
            fh.write(f"{r[0]}\t{r[1]}\t{r[2]}\t{r[3]:.1f}\t{r[4]}\n")
    if all(np.isfinite(snr)):
        np.savetxt(os.path.join(outdir, f"{prefix}snr.txt"), snr, fmt="%.2f")
    else:
        print(f"{label}No (valid) error column in some files: no S/N file written (use S/N 'auto').")
    if times is not None:
        missing = [r[1] for r in rows if r[1] >= len(times)]
        if missing:
            sys.exit(f"Error: no time for input {missing} in the times file.")
        with open(os.path.join(outdir, f"{prefix}times.dat"), "w") as fh:
            for r in rows:
                fh.write(times[r[1]] + "\n")

    print(f"{label}{len(spectra)} spectra, {len(grid)} pixels each, {lam[0]:.3f}-{lam[-1]:.3f} A, "
          f"{step_kms:.4f} km/s per pixel.")
    print(f"{label}Spectangular, Data tab: Path {os.path.abspath(outdir)}, Prefix '{prefix}', Extension '{ext}', "
          f"format ASCII, spectra {first} to {first + len(spectra) - 1}"
          + (f", times file {prefix}times.dat." if times is not None else "."))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="table files or glob patterns (sorted by name)")
    ap.add_argument("-o", "--outdir", default="spectangular_input", help="output folder")
    ap.add_argument("--prefix", default="spec_", help="file name prefix (Data tab: Prefix)")
    ap.add_argument("--ext", default=".txt", help="extension (Data tab: Extension)")
    ap.add_argument("--first", type=int, default=0, help="index of the first spectrum")
    ap.add_argument("--wmin", type=float, help="lower wavelength limit [A]")
    ap.add_argument("--wmax", type=float, help="upper wavelength limit [A]")
    ap.add_argument("--step-kms", type=float, default=0.0,
                    help="grid step in km/s (default: the finest original pixel step in the range)")
    ap.add_argument("--grid-from", help="use the log10(lambda) grid (first column) of this file, e.g. a "
                    "spectrum of an existing data set, instead of --wmin/--wmax/--step-kms")
    ap.add_argument("--sort", choices=["name", "none"], default="name",
                    help="order of the spectra: by file name (STELLA: chronological) or as given")
    ap.add_argument("--min-pixels", type=int, default=10)
    ap.add_argument("--times", help="times of the input tables, one per line in the sorted order; "
                    "writes <prefix>times.dat for the spectra written")
    ap.add_argument("--common", action="store_true", help="spectra with different wavelength ranges: use those "
                    "that cover --wmin/--wmax, or the largest group with a common range")
    ap.add_argument("--groups", action="store_true", help="spectra with different wavelength ranges: write all "
                    "groups of spectra with a common range, the range in the file names")
    ap.add_argument("--by-object", nargs="?", const="OBJECT", metavar="KEY",
                    help="FITS: write the spectra of each object separately (header keyword, default OBJECT); "
                    "the name of the object is part of the file names; can be combined with --groups")
    ap.add_argument("--min-overlap", type=float, default=20.0, help="with --common and no --wmin/--wmax: "
                    "least width of the common range [A]")
    ap.add_argument("--list-ranges", action="store_true", help="print the wavelength range of every input "
                    "spectrum and stop")
    ap.add_argument("--fits-hdu", help="FITS: table extension (number from 1, or name); default: the first "
                    "table with a wavelength and a flux column")
    ap.add_argument("--fits-wave", help="FITS: name of the wavelength column")
    ap.add_argument("--fits-flux", help="FITS: name of the flux column")
    ap.add_argument("--fits-error", help="FITS: name of the error column (a variance column is "
                    "found automatically)")
    ap.add_argument("--wave-unit", choices=["A", "nm", "um"], default="A", help="FITS: unit of the wavelength")
    ap.add_argument("--no-mask", action="store_true", help="FITS: do not remove pixels flagged in a mask column")
    ap.add_argument("--times-from-header", nargs="?", const="HJD-OBS", metavar="KEY",
                    help="FITS: take the times from this header keyword (default HJD-OBS) and write "
                    "<prefix>times.dat")
    ap.add_argument("--header-keys", default="OBJECT DATE-OBS UT-OBS EXPTIME JD-OBS HJD-OBS SNR AIRMASS "
                    "BARYVEL HELIVEL RADVEL", help="FITS: keywords listed in <prefix>headers.txt")
    ap.add_argument("--classes", help="file 'index class' (A, B, reject): write A and B as two sets")
    ap.add_argument("--prefix-a", default="A_", help="with --classes: prefix of the spectra of class A")
    ap.add_argument("--prefix-b", default="B_", help="with --classes: prefix of the spectra of class B")
    ap.add_argument("--first-a", type=int, default=0, help="with --classes: first index of class A")
    ap.add_argument("--first-b", type=int, default=0, help="with --classes: first index of class B")
    args = ap.parse_args()
    OPT.fits_hdu = (int(args.fits_hdu) if args.fits_hdu.isdigit() else args.fits_hdu) if args.fits_hdu else None
    OPT.fits_wave, OPT.fits_flux, OPT.fits_error = args.fits_wave, args.fits_flux, args.fits_error
    OPT.wave_unit, OPT.no_mask = args.wave_unit, args.no_mask

    files = []
    for p in args.inputs:
        hits = glob.glob(p)
        files += hits if hits else [p]
    if args.sort == "name":
        files = sorted(dict.fromkeys(files), key=os.path.basename)
    if not files:
        sys.exit("No input files.")

    times = None
    if args.times and args.times_from_header:
        sys.exit("Error: use either --times or --times-from-header.")
    if args.times_from_header:
        times = []
        for p in files:
            if not is_fits(p):
                sys.exit(f"Error: {p} is not a FITS file: --times-from-header needs FITS headers.")
            try:
                read_header_only(p)
            except ValueError as exc:
                sys.exit(f"Error: {exc}")
            key = args.times_from_header
            if key not in HEADERS[p]:
                sys.exit(f"Error: {p}: keyword {key} not in the header.")
            times.append(repr(float(HEADERS[p][key])) if not isinstance(HEADERS[p][key], str)
                         else str(HEADERS[p][key]))
    elif args.times:
        times = read_times(args.times)
        if len(times) > len(files):
            sys.exit(f"Error: {args.times} has {len(times)} times, but there are only {len(files)} input tables.")
        if len(times) < len(files):
            print(f"Note: {args.times} has {len(times)} times for {len(files)} input tables: inputs "
                  f"{len(times)}-{len(files) - 1} have no time (allowed only if they are not written).")

    classes = read_classes(args.classes) if args.classes else None
    if classes is not None:
        extra = sorted(i for i in classes if not 0 <= i < len(files))
        if extra:
            sys.exit(f"Error: {args.classes}: indices {extra} outside 0-{len(files) - 1} (input tables).")

    spectra = []
    for i, p in enumerate(files):
        if classes is not None and classes.get(i) not in ("A", "B"):
            continue                     # rejected or unclassified: not even read
        try:
            spectra.append((i, p) + read_table(p))
        except (OSError, ValueError) as exc:
            sys.exit(f"Error: {exc}")

    if args.list_ranges:
        print(range_table(spectra))
        return
    if args.by_object and classes is not None:
        sys.exit("Error: --by-object cannot be combined with --classes.")
    if args.groups and classes is not None:
        sys.exit("Error: --groups cannot be combined with --classes.")
    if classes is None:
        if args.by_object:
            sets = split_objects(spectra, args.by_object)
            for obj, sel in sets:
                print(f"\nObject {obj}: {len(sel)} spectra (inputs {[x[0] for x in sel]})")
        else:
            sets = [(None, spectra)]
        for obj, sel in sets:
            pre = args.prefix if obj is None else f"{args.prefix}{obj}_"
            if args.groups:
                write_groups(sel, pre, args, times)
            else:
                write_set(sel, args.outdir, pre, args.ext, args.first, args, times,
                          label="" if obj is None else f"[{obj}] ")
        return
    rej = [i for i in range(len(files)) if classes.get(i) == "reject"]
    unk = [i for i in range(len(files)) if i not in classes]
    for c, prefix, first in (("A", args.prefix_a, args.first_a), ("B", args.prefix_b, args.first_b)):
        sel = [s for s in spectra if classes[s[0]] == c]
        if not sel:
            print(f"Class {c}: no spectra.")
            continue
        print(f"\nClass {c}:")
        write_set(sel, args.outdir, prefix, args.ext, first, args, times, label=f"[{c}] ")
    print(f"\nLeft out: rejected {rej if rej else 'none'}; not classified {unk if unk else 'none'}.")


if __name__ == "__main__":
    main()
