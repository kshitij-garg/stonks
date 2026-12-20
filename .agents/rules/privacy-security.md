# Privacy, Security, and PII Protection Protocol

## Zero Tolerance for Private & Financial Data Exposure
1. **Never Commit Personal Portfolio Data**:
   - Real holdings, broker statements (Zerodha, Groww, Angel One, Upstox, ICICI Direct, CAS), investment amounts, account IDs, or custom portfolio CSVs must **NEVER** be committed or pushed to Git.
   - The **ONLY** permitted portfolio fixture in this repository is the synthetic public file: `data/sample_holdings.csv`.
   - Any new test data or mock holdings must use fabricated quantities, synthetic prices, and generic demonstration data.

2. **Strict File Quarantine**:
   - All spreadsheet formats (`*.csv`, `*.tsv`, `*.xlsx`, `*.xls`, `*.ods`) are quarantined by `.gitignore`, except `!data/sample_holdings.csv`.
   - Never override or remove the `.csv` ignore pattern in `.gitignore`.
   - Never stage files matching `*holding*`, `*portfolio*`, `*statement*`, `*order*`, `*basket*`, or `*trade*`.
   - Never commit local backup bundles (`*.bundle`), archives (`*.tar.gz`, `*.zip`), or temporary data dumps (`exports/`, `baskets/`).

3. **Secrets, Keys & Credentials**:
   - Never commit API keys, tokens (e.g. GitHub tokens, AWS keys, broker API secrets), passwords, `.env` files, or certificates (`*.pem`, `*.key`, `*.pfx`).
   - If an API key or authentication mechanism is needed in the future, it must be loaded strictly via environment variables or `.env.example` templates with empty dummy values.

4. **Pre-Commit and Pre-Push Auditing**:
   - Before executing `git add`, `git commit`, or `git push`, the agent must inspect `git status` and `git diff --cached --name-only` to ensure no sensitive files or broker dumps are staged.
   - Both `.githooks/pre-commit` and `.githooks/pre-push` hooks are active and will automatically reject commits and pushes containing disallowed CSVs, private keys, or credentials.

5. **Browser Privacy**:
   - Per `browser.md`, Mozilla Firefox is the user's default browser. Do not launch or record headless Chrome sessions on external accounts or broker sites.
