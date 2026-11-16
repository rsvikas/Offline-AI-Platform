#!/usr/bin/env python3
"""
Simple demo script to create a minimal knowledge database for testing.
"""

import os
import sqlite3
import logging
from pathlib import Path

# Configure logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Constants
OUTPUT_DIR = "./app/src/main/assets/databases"
DB_FILE = os.path.join(OUTPUT_DIR, "knowledge.db")

def create_demo_database():
    """Create a simple demo database for testing."""
    logger.info("Creating demo knowledge database...")
    
    # Ensure output directory exists
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    
    # Connect to database
    conn = sqlite3.connect(DB_FILE)
    cursor = conn.cursor()
    
    try:
        # Create tables
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS documents (
                id TEXT PRIMARY KEY,
                name TEXT,
                page_count INTEGER
            )
        ''')
        
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS chunks (
                id TEXT PRIMARY KEY,
                document_name TEXT,
                page_number INTEGER,
                content TEXT,
                token_count INTEGER,
                embedding BLOB
            )
        ''')
        
        # Create FTS5 virtual table
        cursor.execute('''
            CREATE VIRTUAL TABLE IF NOT EXISTS fts_chunks USING fts5(
                documentName, pageNumber UNINDEXED, content,
                content='chunks', content_rowid='rowId',
                tokenize='unicode61 remove_diacritics 2'
            )
        ''')
        
        # Insert demo data
        demo_documents = [
            ("doc1", "Sample Legal Document", 5),
            ("doc2", "Another Legal Document", 3)
        ]
        
        cursor.executemany('''
            INSERT OR REPLACE INTO documents 
            (id, name, page_count)
            VALUES (?, ?, ?)
        ''', demo_documents)
        
        demo_chunks = [
            ("doc1_chunk1", "Sample Legal Document", 1, 
             "This is a sample legal document. It contains various sections and subsections. Section 3(a) describes the primary provisions.", 25, b''),
            ("doc1_chunk2", "Sample Legal Document", 2, 
             "Section 3(b) outlines exceptions. The Act governs legal procedures and compliance requirements.", 18, b''),
            ("doc2_chunk1", "Another Legal Document", 1, 
             "This document outlines contractual obligations. Clause 2.5 addresses termination conditions.", 14, b''),
            ("doc2_chunk2", "Another Legal Document", 2, 
             "Signing parties must understand their responsibilities. Paragraph 4.1 details payment terms.", 15, b'')
        ]
        
        cursor.executemany('''
            INSERT OR REPLACE INTO chunks 
            (id, document_name, page_number, content, token_count, embedding)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', demo_chunks)
        
        # Trigger FTS5 rebuild
        cursor.execute("INSERT INTO fts_chunks(fts_chunks) VALUES('rebuild')")
        
        conn.commit()
        logger.info("Demo database created successfully")
        
        # Show statistics
        cursor.execute("SELECT COUNT(*) FROM documents")
        doc_count = cursor.fetchone()[0]
        cursor.execute("SELECT COUNT(*) FROM chunks")
        chunk_count = cursor.fetchone()[0]
        logger.info(f"Created {doc_count} documents and {chunk_count} chunks")
        
        # Test FTS5 search
        logger.info("Testing FTS5 search...")
        cursor.execute('''
            SELECT c.id, c.document_name, c.page_number, snippet(fts_chunks, 2, char(2), char(3), '…', 24)
            FROM fts_chunks JOIN chunks c ON c.rowId = fts_chunks.rowid
            WHERE fts_chunks MATCH 'section'
            LIMIT 5
        ''')
        
        results = cursor.fetchall()
        if results:
            logger.info("FTS5 results for 'section':")
            for row in results:
                logger.info(f"  - {row[0]}: {row[3]}")
        else:
            logger.info("No results found for 'section'")
            
    except Exception as e:
        logger.error(f"Error creating demo database: {e}")
        raise
    finally:
        conn.close()

if __name__ == "__main__":
    create_demo_database()