"""Summarize a time-limited RAM sample without identifying processes or containers."""
import argparse
import csv
import json
from pathlib import Path
from statistics import median

FIELDS = {
    "threads", "processes", "index", "elapsed_ms", "read_ms", "unavailable", "largest_threads",
    "resident_kib", "resident_high_kib", "data_kib", "file_kib", "anon_kib", "shared_kib",
    "swap_kib", "virtual_kib", "largest_resident_kib", "largest_anon_kib", "largest_data_kib",
    "cg_kib",
    *("cg_"+k+"_kib" for k in (
        "anon","file","inactive_file","active_file","file_dirty","slab","sock","kernel",
        "rss","cache","mapped_file","shmem","total_rss","total_cache","total_inactive_file"
    )),
}


def valid(rows, count=61, step=30):
    if not (1 <= len(rows) <= count <= 90) or step not in (15,30,60):
        raise ValueError("Invalid memory sample count")
    data=[]
    for i,r in enumerate(rows):
        if (not isinstance(r,dict) or r.keys()-FIELDS or r.get("index")!=i
                or not {"elapsed_ms","read_ms"}<=r.keys() or
                any(type(n) is not int or n<0 or n>2**53 for n in r.values())):
            raise ValueError("Unknown memory sample")
        if r.get("unavailable"):
            if i!=len(rows)-1 or r["unavailable"]!=1:
                raise ValueError("Sample after trial ended")
            continue
        if (r.get("processes") not in range(1,65) or not r.get("resident_kib")
                or abs(r["elapsed_ms"]-i*step*1000)>2000 or r["read_ms"]>=step*1000):
            raise ValueError("Inconsistent memory sample")
        data.append(r)
    return data


def summarize(rows,count=61,step=30):
    data=valid(rows,count,step)
    complete=len(data)==count
    result=dict(complete=complete,samples=len(data),expected=count,step_s=step,
                span_ms=data[-1]["elapsed_ms"]-data[0]["elapsed_ms"] if data else 0,
                peak_read_ms=max(r["read_ms"] for r in rows))
    breakdown=[]
    for k in sorted(FIELDS-{"index","elapsed_ms","read_ms","unavailable"}):
        eligible=[(r["elapsed_ms"],r[k]) for r in data if k in r]
        if not eligible:
            continue
        values=[v for _,v in eligible]
        out=dict(field=k,samples=len(values),start=values[0],end=values[-1],
                 low=min(values),high=max(values),net=None,median_change_per_min=None)
        # Do not extrapolate past an early termination or a worker count change.
        if complete and len(eligible)==count and len({r["processes"] for r in data})==1:
            out.update(net=values[-1]-values[0])
            rates=[(b-a)*60000/(v-u) for i,(u,a) in enumerate(eligible)
                   for v,b in eligible[i+1:] if v-u>=120000]
            if rates:
                out["median_change_per_min"]=round(median(rates),3)
        breakdown.append(out)
    return result,breakdown


def export(source,root,count=61,step=30):
    rows=[json.loads(s) for s in source.read_bytes().splitlines()]
    summary,breakdown=summarize(rows,count,step)
    root.mkdir(parents=True,exist_ok=False)
    (root/"summary.json").write_text(json.dumps(summary,indent=2)+"\n",encoding="utf8")
    for name,items in (("memory",rows),("trend",breakdown)):
        with (root/(name+".csv")).open("x",encoding="utf8",newline="") as f:
            writer=csv.DictWriter(f,fieldnames=list(dict.fromkeys(k for r in items for k in r))
                                  or ["field"],lineterminator="\n")
            writer.writeheader()
            writer.writerows(items)
    return summary,breakdown


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("destination",type=Path)
    parser.add_argument("--count",type=int,default=61)
    parser.add_argument("--step",type=int,default=30)
    a=parser.parse_args()
    print(export(a.source,a.destination,a.count,a.step)[0])
