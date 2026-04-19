https://medium.com/p/6825946e1bbd

Usage
-----
    python flix.py                      # first run: interactive setup, then claim
    python flix.py --setup              # re-run setup, overwrite config
    python flix.py --rotate-mac         # rotate MAC if quota exhausted, then claim
    python flix.py --force-rotate       # rotate MAC unconditionally, then claim
    python flix.py --loop --rotate-mac  # auto-reclaim forever
    python flix.py --show-config        # print saved config path + values
