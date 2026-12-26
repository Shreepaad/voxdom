"""Test of favoured words: names.tsv (kind, sentence, words) spoken by several voices, each with a list of words.

kind   name: the words are said and in the list. absent: a name is said that isn't in the list, a similar one is.
       plain: an ordinary sentence, and the list has words that sound like something in it.
SET=check uses check.tsv instead: other lines, tried only after the rules were settled on names.tsv.
Use: python3 names.py clips             makes clips/name*.wav and clips/names.tsv
     python3 names.py jobs 50           writes out/names50.tsv: clip, its list of 50 words (words.txt fills it up)
     python3 names.py score out/x.tsv…  word errors, names right and sentences changed; HALF=0 or 1 for half the lines
"""
import csv, os, random, re, subprocess, sys
from pathlib import Path

os.chdir(Path(__file__).parent)
VOICES = ["Samantha (English (US))", "Daniel (English (UK))", "Karen", "Moira (English (Ireland))", "Rishi (English (India))",
          "Tessa (English (South Africa))", "Reed (English (US))", "Shelley (English (UK))", "Tara", "Flo (English (US))",
          "Aman (English (India))", "Rocko (English (US))"]
EACH = 4   # voices per line
SET = os.environ.get("SET", "names")


def rows(path):
    return list(csv.reader(open(path), delimiter="\t", quoting=csv.QUOTE_NONE))


def clips():
    Path("clips").mkdir(exist_ok=True)
    with open(f"clips/{SET}.tsv", "w") as f:
        for i, (kind, line, words) in enumerate(rows(f"{SET}.tsv")):
            for k in range(EACH):
                voice, name = VOICES[(i + k * 3) % len(VOICES)], f"{SET[:-1]}{i:03}_{k}"
                subprocess.run(["say", "-v", voice, "-o", f"clips/{name}.wav", "--data-format=LEI16@16000", line], check=True)
                f.write("\t".join((name, str(i), voice, kind, line, words)) + "\n")


def jobs(n):
    pool = [w for (w,) in rows("words.txt")]
    Path("out").mkdir(exist_ok=True)
    with open(f"out/{SET}{n}.tsv", "w") as f:
        for name, i, _, _, _, words in rows(f"clips/{SET}.tsv"):
            rng = random.Random(int(i))
            own = words.split(";")
            some = own + rng.sample([w for w in pool if w not in own], n - len(own))
            rng.shuffle(some)
            f.write(name + "\t" + "|".join(some) + "\n")


SAME = [("dot com", ".com"), ("dot org", ".org"), ("hackernews", "hacker news"), ("ten", "10"), ("seven", "7"), ("o b s", "obs")]


def norm(s):
    s = s.lower().replace("’", "'")
    for a, b in SAME:
        s = re.sub(rf"\b{a}\b", b, s) if a[0] != "." else s
    s = s.replace(" .com", ".com").replace(" .org", ".org")
    return re.sub(r"[^a-z0-9' ]+", " ", re.sub(r"\.(com|org)", r" \1", s)).split()


def errors(a, b):
    d = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        p, d[0] = d[0], i
        for j, y in enumerate(b, 1):
            p, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, p + (x != y))
    return d[-1]


def score(paths):
    idx = {r[0]: r for r in rows(f"clips/{SET}.tsv")}
    half = os.environ.get("HALF")
    base = None
    for path in paths:
        got = {r[0].removesuffix(".wav"): r for r in rows(path) if len(r) >= 3 and r[0].removesuffix(".wav") in idx}
        got = {c: r for c, r in got.items() if half is None or int(idx[c][1]) % 2 == int(half)}
        e, n, right, names, ms, extra, changed = {}, {}, 0, 0, [], [], {}
        for c, r in got.items():
            _, _, voice, kind, line, words = idx[c]
            ref, hyp = norm(line), norm(r[2])
            e[kind], n[kind] = e.get(kind, 0) + errors(ref, hyp), n.get(kind, 0) + len(ref)
            ms.append(float(r[1]))
            if kind == "name":
                for w in words.split(";"):
                    names += 1
                    right += f" {' '.join(norm(w))} " in f" {' '.join(hyp)} "
            elif base and hyp != norm(base[c][2]):   # what the list did to a sentence without its words
                better = errors(ref, hyp) - errors(ref, norm(base[c][2]))
                changed.setdefault(kind, []).append(better)
            if os.environ.get("SHOW") and hyp != (norm(base[c][2]) if base else ref):
                print(f"   {kind:6} {line} -> {r[2]}" + (f"   (was {base[c][2]})" if base else ""))
        base = base or got
        ms.sort()
        worse = {k: sum(x > 0 for x in v) for k, v in changed.items()}
        print(f"{Path(path).stem:26} names {right}/{names} {100 * right / names:.0f}%  word errors: " +
              "  ".join(f"{k} {100 * e[k] / n[k]:.1f}%" for k in e) +
              f"  made worse: plain {worse.get('plain', 0)}, absent {worse.get('absent', 0)}" +
              f"  ms {ms[len(ms) // 2]:.0f} (p95 {ms[int(len(ms) * .95)]:.0f})")


if __name__ == "__main__":
    {"clips": lambda a: clips(), "jobs": lambda a: jobs(int(a[0])), "score": score}[sys.argv[1]](sys.argv[2:])
