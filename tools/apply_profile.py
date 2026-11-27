#!/usr/bin/env python3
"""Apply checked-in profiles to existing sdkconfig without touching credentials."""
import argparse
import re
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
LINE=re.compile(r"^(?:# (CONFIG_[A-Z0-9_]+) is not set|(CONFIG_[A-Z0-9_]+)=.*)$")
SECRET={"CONFIG_FC_SSID","CONFIG_FC_PASSWORD","CONFIG_FC_LED_TOKEN"}

def key(line):
    m=LINE.fullmatch(line)
    return (m.group(1) or m.group(2)) if m else None

def merge(config, profiles):
    settings={}
    for profile in profiles:
        for line in profile.splitlines():
            k=key(line)
            if k:
                if k in SECRET:
                    raise ValueError("Profiles cannot modify credentials")
                settings[k]=line
    if not settings:
        raise ValueError("No settings found")
    base="\n".join(line for line in config.splitlines() if key(line) not in settings).rstrip("\n")
    return base+"\n\n"+"\n".join(settings.values())+"\n"

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("profiles",nargs="+",choices=sorted(p.stem for p in (ROOT/"profiles").glob("*.defaults")))
    parser.add_argument("--config",type=Path,default=Path("sdkconfig"))
    args=parser.parse_args()
    config=args.config
    original=config.read_text()
    updated=merge(original,[(ROOT/"profiles"/(name+".defaults")).read_text() for name in args.profiles])
    # Keep file permissions and never print the configuration.
    config.write_text(updated)
    print("Applied: "+", ".join(args.profiles))
if __name__=="__main__":
    main()
