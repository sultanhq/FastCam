#!/usr/bin/env python3
"""Opt-in, fail-closed patch for esp32-camera 2.1.3's original ESP32 JPEG filter.
Run after idf.py reconfigure; rerun build. Never patch a different driver version.
"""
import argparse
from pathlib import Path
import hashlib

UPSTREAM_BLOB = '414c79595efb0425000682801012ae444dcfc17a'
def git_blob_sha(source):
    data=source.encode('utf-8')
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()

OLD = '''    // manually unrolling 4 iterations of the loop here
    for (size_t i = 0; i < end; ++i) {
        dst[0] = dma_el[0].sample1;
        dst[1] = dma_el[1].sample1;
        dst[2] = dma_el[2].sample1;
        dst[3] = dma_el[3].sample1;
        dma_el += 4;
        dst += 4;
    }
    return elements;'''
NEW = '''    // FastCam experimental packed output; original Espressif license retained.
    // Use explicit alignment check; memcpy avoids aliasing violations.
    for (size_t i = 0; i < end; ++i) {
        uint32_t packed = (uint32_t)dma_el[0].sample1
                        | ((uint32_t)dma_el[1].sample1 << 8)
                        | ((uint32_t)dma_el[2].sample1 << 16)
                        | ((uint32_t)dma_el[3].sample1 << 24);
        if (((uintptr_t)dst & 3u) == 0) {
            __builtin_memcpy(__builtin_assume_aligned(dst, 4), &packed, 4);
        } else {
            dst[0] = packed; dst[1] = packed >> 8;
            dst[2] = packed >> 16; dst[3] = packed >> 24;
        }
        dma_el += 4;
        dst += 4;
    }
    for (size_t i = 0; i < elements % 4; ++i) dst[i] = dma_el[i].sample1;
    return elements;'''

def transform(source, undo=False):
    a,b = (NEW,OLD) if undo else (OLD,NEW)
    # Verify target function, not just a loose sequence in another filter.
    start=source.index('static size_t IRAM_ATTR ll_cam_dma_filter_jpeg(')
    end=source.index('\n}',start)
    section=source[start:end]
    if section.count(b)==1 and a not in section: return source
    if section.count(a)!=1: raise ValueError('Unexpected driver source; no changes made')
    return source[:start]+section.replace(a,b,1)+source[end:]

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--undo',action='store_true')
    parser.add_argument('--driver',type=Path,default=Path('managed_components/espressif__esp32-camera/target/esp32/ll_cam.c'))
    args=parser.parse_args()
    source=args.driver.read_text()
    stock=transform(source,True)
    if git_blob_sha(stock)!=UPSTREAM_BLOB:
        raise SystemExit('Expected exact upstream v2.1.3 ll_cam.c; no changes made')
    updated=transform(source,args.undo)
    if updated!=source:args.driver.write_text(updated)
    print('Packed DMA patch removed' if args.undo else 'Packed DMA patch applied (experimental)')
if __name__=='__main__': main()
