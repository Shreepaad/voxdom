import sys, re, csv
def norm(s):
    s = s.lower().replace("chess.com","chess dot com").replace("1.5","one point five").replace("1st","first").replace("2nd","second")
    s = s.replace("one-minute","one minute").replace("5 30","five thirty").replace("5.30","five thirty").replace("530","five thirty").replace("5:30","five thirty").replace("imessage","i message").replace("lofi","lo fi").replace("lo-fi","lo fi")
    return re.sub(r"[^a-z0-9' ]+"," ",s).split()
def ed(a,b):
    d=list(range(len(b)+1))
    for i,x in enumerate(a,1):
        p,d[0]=d[0],i
        for j,y in enumerate(b,1): p,d[j]=d[j],min(d[j]+1,d[j-1]+1,p+(x!=y))
    return d[len(b)]
ref={r[0]:r[2] for r in csv.reader(open(sys.argv[1]),delimiter="\t")}
for f in sys.argv[2:]:
    rows=[l.rstrip("\n").split("\t") for l in open(f) if l.startswith("c") and "\t" in l]
    E=N=exact=0; ms=[]
    bad=[]
    for c,m,t in rows:
        c=c.replace(".wav",""); r=norm(ref[c]); h=norm(t); e=ed(r,h); E+=e; N+=len(r); exact+=e==0; ms.append(float(m))
        if e: bad.append(f"   {c}: {t}")
    ms.sort()
    print(f"{f}: WER {100*E/N:.1f}%  exact {exact}/{len(rows)}  median {ms[len(ms)//2]:.0f} ms  max {ms[-1]:.0f} ms")
    print("\n".join(bad))
