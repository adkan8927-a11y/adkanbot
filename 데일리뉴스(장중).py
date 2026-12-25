#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""데일리뉴스(장중) 얇은 래퍼 — 통합 엔진 news_pipeline.py 호출"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from news_pipeline import main

if __name__ == "__main__":
    main(default_mode="장중")
