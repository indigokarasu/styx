#!/usr/bin/env python3
"""Re-pull redacted transactions from Plaid and update the database.

Usage:
    python3 plaid_repull.py [--start-date YYYY-MM-DD] [--end-date YYYY-MM-DD]
"""

import argparse
import os
import sqlite3
import sys
from datetime import date as day
from datetime import timedelta

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

TXN_DB = os.path.expanduser('~/.hermes/data/transactions.db')

def parse_args(argv=None):
    """The window to pull; the last 90 days unless told otherwise."""
    parser = argparse.ArgumentParser(description='Re-pull redacted transactions from Plaid')
    parser.add_argument('--start-date', type=day.fromisoformat, default=None, help='YYYY-MM-DD (default: 90 days before the end)')
    parser.add_argument('--end-date', type=day.fromisoformat, default=None, help='YYYY-MM-DD (default: today)')
    args = parser.parse_args(argv)
    args.end_date = args.end_date or day.today()
    args.start_date = args.start_date or args.end_date - timedelta(days=90)
    if args.start_date > args.end_date:
        parser.error('--start-date is after --end-date')
    return args

def pull(plaid_post, token, start, end):
    """Every transaction in the window, page by page."""
    txns = []
    while True:
        result = plaid_post('/transactions/get', {
            'access_token': token,
            'start_date': start.isoformat(),
            'end_date': end.isoformat(),
            'options': {'count': 500, 'offset': len(txns)}
        })
        if 'error' in result:
            print(f"Error: {result['error'][:100]}")
            return txns
        page = result.get('transactions', [])
        txns += page
        if not page or len(txns) >= result.get('total_transactions', 0):
            return txns

def main():
    args = parse_args()
    from styx_common import plaid_post  # after parse_args: it answers --help itself
    txn_conn = sqlite3.connect(TXN_DB)

    # Get redacted transaction IDs and dates
    redacted = txn_conn.execute('''
        SELECT transaction_id, date, amount
        FROM transactions
        WHERE name LIKE '%*%' AND merchant_name IS NULL
        ORDER BY date DESC
    ''').fetchall()

    print(f"Found {len(redacted)} redacted transactions")

    # Get all access tokens
    tokens = txn_conn.execute('SELECT access_token FROM plaid_items').fetchall()

    # For each token, pull the transactions in the window
    updates = []
    for (token,) in tokens:
        for t in pull(plaid_post, token, args.start_date, args.end_date):
            name = t.get('name', '')
            merchant = t.get('merchant_name', '')
            txn_id = t['transaction_id']

            # Check if this transaction ID is in our redacted list
            for red_id, red_date, red_amount in redacted:
                if txn_id == red_id:
                    # Check if the new data is better
                    if name and name != '***************' and name != '**************':
                        print(f"  FOUND: {red_date} ${red_amount} → {name} (merchant: {merchant})")
                        updates.append((txn_id, name, merchant, red_date, red_amount))
                    else:
                        print(f"  STILL REDACTED: {red_date} ${red_amount} (name: '{name}', merchant: '{merchant}')")

    if updates:
        print(f"\nUpdating {len(updates)} transactions...")
        for txn_id, name, merchant, date, amount in updates:
            txn_conn.execute(
                'UPDATE transactions SET name = ?, merchant_name = ? WHERE transaction_id = ?',
                (name, merchant, txn_id)
            )
        txn_conn.commit()
        print("Done!")
    else:
        print("\nNo new data available from Plaid for redacted transactions.")

    # Show remaining redacted
    remaining = txn_conn.execute('''
        SELECT date, amount, name FROM transactions
        WHERE name LIKE '%*%' AND merchant_name IS NULL
        ORDER BY date DESC
    ''').fetchall()

    if remaining:
        print(f"\n{len(remaining)} still redacted:")
        for date, amount, name in remaining:
            print(f"  {date}  ${amount:>8.2f}  {name}")

    txn_conn.close()

if __name__ == '__main__':
    main()