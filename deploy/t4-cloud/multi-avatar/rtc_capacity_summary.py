"""Apply the existing paired quality test before assessing the weak-link budget."""
import argparse
import json
from pathlib import Path

from rtc_capacity import compare
from rtc_capacity_probe import BUDGET_CASES
from rtc_efficiency_summary import screen, write
from rtc_encode_summary import number
from rtc_h264_summary import accepts


def assess(data, name, reverse, caps):
    if name not in BUDGET_CASES or not accepts(caps, "Main"):
        raise ValueError("Main is not available for this test")
    rate, options = BUDGET_CASES[name]
    if data.get("delta") != options:
        raise ValueError("Unexpected profile options")
    rows, report = screen(data,name,reverse,rate)
    for clean, raw in zip(rows,data["pairs"],strict=True):
        idc = 66 if clean["arm"] == "A" else 77
        clean.update(profile_idc=number(raw,"profile_idc",idc,idc,True),
                     level_idc=number(raw,"level_idc",42,42,True),
                     sequence_headers=number(raw,"sequence_headers",int(clean["i"]==0),clean["nals"],True))
    volumes = compare(rows)
    limited = volumes["B"]["payload"] * 8 <= 5400*20*len(rows[::2])
    report.update(browser=caps["browser"],encoding="Main",preset=options.get("preset","p4"),
                  rate_kbps=rate,delta=options,capacity=volumes,within_budget=limited,
                  eligible_for_repeat=bool(report["eligible"] and limited and not reverse))
    return rows, report


def export(source, dest, name, caps, reverse=False):
    rows, report = assess(json.loads(source.read_bytes()),name,reverse,caps)
    return write(rows,report,dest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("target",type=Path)
    parser.add_argument("case",choices=tuple(BUDGET_CASES))
    parser.add_argument("capabilities",type=Path)
    parser.add_argument("--reverse",action="store_true")
    args = parser.parse_args()
    output = export(args.source,args.target,args.case,json.loads(args.capabilities.read_bytes()),args.reverse)
    print("quality",output["eligible"],"budget",output["within_budget"])
