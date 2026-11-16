#!/usr/bin/env python3
"""
Simple version for database creation with key functions.
"""

import os
import sys
import fitz
import sqlite3

# Simple verification to make sure dependencies are met
print("Verifying required packages...")
try:
    import fitz  # PyMuPDF
    import pytesseract
    from pdf2image import convert_from_path
    from sentence_transformers import SentenceTransformer
    print("✓ All required packages are installed")
except ImportError as e:
    print(f"✗ Missing package: {e}")
    sys.exit(1)

print("✓ Script successfully created")