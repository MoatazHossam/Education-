"""CIA static rule catalog for D365 F&O and the rule evaluation over parsed elements.

Every diagnostic produced here has ``source = cia_static``. Classifications:
  confirmed_metadata_issue       - a deterministic fact in the metadata (e.g. table without primary index)
  static_risk_indicator          - a code/metadata pattern that often causes problems; needs review
  runtime_verification_required  - only runtime evidence (trace parser, telemetry, volumes) can confirm it
  observation                    - informational
"""

from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from cia.core.masking import mask_value, redact_line
from cia.d365.metadata import FINANCIAL_HINTS, ElementInfo
from cia.d365.xpp import CodeUnit, XClass, XMethod, extension_target, handler_targets

# rule_id: (category, severity, classification, title, remediation)
RULES: dict[str, tuple[str, str, str, str, str]] = {
    "XPP-BP-001": ("best_practice", "medium", "static_risk_indicator", "doInsert/doUpdate/doDelete bypasses table methods",
                   "Use insert()/update()/delete() so validation, events and overridden data methods run; document deliberate exceptions."),
    "XPP-BP-002": ("best_practice", "medium", "static_risk_indicator", "skipDataMethods/skipDatabaseLog/skipEvents disables business logic",
                   "Avoid skipping data methods, events or database log unless justified and documented."),
    "XPP-BP-003": ("best_practice", "low", "observation", "Hardcoded user-facing text instead of a label",
                   "Create a label (@LabelFile:Id) and use it so text is translatable and consistent."),
    "XPP-BP-004": ("best_practice", "medium", "static_risk_indicator", "Hardcoded company identifier (dataAreaId)",
                   "Use parameters or configuration instead of fixed company identifiers."),
    "XPP-BP-005": ("best_practice", "medium", "static_risk_indicator", "Hardcoded URL / endpoint in X++",
                   "Store endpoints in parameters or configuration tables; keep environments configurable."),
    "XPP-SEC-001": ("security", "high", "static_risk_indicator", "Hardcoded credential in X++ (value masked)",
                    "Remove the value from source, rotate it, and read secrets from Azure Key Vault-backed parameters."),
    "XPP-SEC-SQLI": ("security", "high", "static_risk_indicator", "Dynamic SQL passed to executeQuery/executeUpdate (SQL injection risk)",
                     "Do not concatenate or strFmt values into the SQL string. Build it with bound parameters "
                     "(SqlStatementExecutePermission + a parameterised Statement), or use the typed X++ query API."),
    "XPP-SEC-EXEC": ("security", "high", "static_risk_indicator", "Dynamically built X++ passed to runBuf/evalBuf (code injection risk)",
                     "Never build the X++ source for runBuf/evalBuf from form, dialog, args or request values. Replace the "
                     "dynamic code with a fixed set of typed branches, or validate the input against a strict allow-list first."),
    "XPP-SEC-CMDI": ("security", "high", "static_risk_indicator", "Dynamically built OS command run via WinAPI::createProcess / Process::Start (command injection risk)",
                     "Do not concatenate form, dialog, args or request values into a command line. Pass a fixed executable "
                     "with argument values supplied separately and validated against a strict allow-list; avoid building a "
                     "shell command string from input."),
    "XPP-SEC-PATH": ("security", "medium", "static_risk_indicator", "File path built from input opened via an X++/.NET IO class (path traversal risk)",
                     "Do not build the file path for TextIo/BinaryIo/System.IO from form, dialog, args or request values. "
                     "Resolve against a fixed base directory and reject path separators / '..' segments, or map the input "
                     "through an allow-list of permitted file identifiers."),
    "XPP-SEC-SSRF": ("security", "high", "static_risk_indicator", "URL built from input passed to a .NET HTTP client call (server-side request forgery risk)",
                     "Do not send a request to a URL taken from form, dialog, args or request values. Validate the target "
                     "against a strict allow-list of hosts, and reject internal/metadata addresses, before calling "
                     "System.Net.WebRequest/WebClient/HttpClient."),
    "XPP-SEC-LDAP": ("security", "high", "static_risk_indicator", "LDAP/AD search filter built from input passed to a .NET DirectorySearcher (LDAP injection risk)",
                     "Do not concatenate or strFmt form, dialog, args or request values into a DirectorySearcher filter "
                     "(new DirectorySearcher(...) or set_Filter(...)). Escape each value for an LDAP filter (RFC 4515: "
                     "'*', '(', ')', '\\\\', NUL) or map the input through a strict allow-list before building the filter."),
    "XPP-SEC-XSS": ("security", "high", "static_risk_indicator", "Input written as HTML to a control/response without encoding (cross-site scripting risk)",
                    "Do not build the HTML for a FormHtmlControl setHtml()/set_Html() (or a raw Response.Write) from form, "
                    "dialog, args or request values. HTML-encode each value before it reaches the markup, or render it "
                    "through a text (non-HTML) control, so script in the input cannot execute in the browser."),
    "XPP-SEC-XPATH": ("security", "high", "static_risk_indicator", "XPath query built from input passed to SelectNodes/SelectSingleNode (XPath injection risk)",
                      "Do not concatenate or strFmt form, dialog, args or request values into an XPath expression for "
                      "SelectNodes()/SelectSingleNode(). Pass the input as an XPath variable (XsltContext / "
                      "XPathExpression.SetContext) or map it through a strict allow-list before building the query."),
    "XPP-SEC-REDIRECT": ("security", "medium", "static_risk_indicator", "Redirect target built from input (open redirect risk)",
                         "Do not pass a form, dialog, args or request value straight to Response.Redirect() / "
                         "set_RedirectLocation(). Validate the target against a strict allow-list of internal paths / "
                         "hosts, or use a fixed mapping from an input key to a known destination."),
    "XPP-SEC-MAILHEADER": ("security", "medium", "static_risk_indicator", "E-mail header (to/subject/from) built from input (SMTP header injection risk)",
                           "Do not place form, dialog, args or request values into an e-mail header (addTo / setSubject / "
                           "setFrom / MailMessage headers) without stripping CR/LF first. Reject or encode newline "
                           "characters in the value, so extra headers cannot be injected into the message."),
    "XPP-SEC-LOGINJECT": ("security", "medium", "static_risk_indicator", "Log entry built from input written to a log sink without neutralising CR/LF (log injection / forging risk)",
                          "Do not write a form, dialog, args or request value straight to info() / warning() / error() / "
                          "infolog.add() / Debug::printDebug(). Strip or encode CR/LF (and other control characters) "
                          "first, so an attacker cannot forge extra log lines or corrupt the log."),
    "XPP-SEC-CRYPTOKEY": ("security", "high", "static_risk_indicator", "Hard-coded cryptographic key / IV / salt handed to a .NET cipher or key-derivation primitive",
                          "Do not bake key material into source (set_Key / set_IV / Rfc2898DeriveBytes with a literal "
                          "GetBytes(\"...\") key, IV or salt): anyone with the source can decrypt. Load keys from a key "
                          "vault or secure configuration, use a random salt per operation, and rotate compromised keys."),
    "XPP-SEC-LOGLEAK": ("security", "medium", "static_risk_indicator", "Secret-looking value (password / token / connection string / key) written to a log sink (sensitive data in logs)",
                        "Do not log passwords, tokens, secrets, connection strings or keys via info() / warning() / "
                        "error() / infolog.add() / Debug::printDebug(). Remove the secret from the message or mask it, "
                        "so it is not persisted in logs readable beyond its intended audience."),
    "XPP-SEC-FORMATSTR": ("security", "high", "static_risk_indicator", "User input used as the format string of strFmt() / String::Format() (uncontrolled format string)",
                          "Always pass a constant format string and put the input in a format argument "
                          "(strFmt(\"%1\", value), not strFmt(value)). A format string built from form, dialog, args "
                          "or request values lets the caller inject placeholders / corrupt the output."),
    "XPP-SEC-PRIVASSERT": ("security", "high", "static_risk_indicator", "Code Access Security permission asserted (.assert()), elevating code beyond the caller's rights",
                           "Asserting a permission (SqlStatementExecutePermission / InteropPermission / "
                           "FileIOPermission / ...) runs the following code with that right regardless of the caller. "
                           "Keep the asserted block minimal and reviewed, revertAssert() immediately after, and "
                           "prefer .demand() (which only checks) where elevation is not required."),
    "XPP-SEC-EXCEXPOSE": ("security", "medium", "static_risk_indicator", "Exception stack trace / full ToString() written to a user-facing log (information exposure)",
                          "Do not surface an exception's stack trace or ToString() to the user via info() / "
                          "warning() / error() / infolog.add(); log the detail server-side only and show the user a "
                          "generic message, so server internals (paths, SQL, call stacks) are not disclosed."),
    "XPP-SEC-ENTRYAUTH": ("security", "high", "static_risk_indicator", "Client-callable entry point disables the server authorization check ([SysEntryPointAttribute(false)]) (missing authorization)",
                          "A SysEntryPointAttribute(false) turns off the automatic server-side authorization "
                          "(customized-permission) check for a method reachable from the client. Use "
                          "SysEntryPointAttribute(true) (the default) so the entry point is access-checked, or if the "
                          "check is genuinely not required, document why and enforce authorization explicitly."),
    "XPP-SEC-TEMPFILE": ("security", "medium", "static_risk_indicator", "Insecure temporary file (predictable name via Path::GetTempFileName, or a hard-coded temp-directory path)",
                         "Create the temporary file with a cryptographically random name (System.IO.Path::GetRandomFileName) "
                         "in a per-user or configured directory, open it exclusively (create-new, not create-or-open), and "
                         "avoid fixed, world-writable locations such as C:\\Temp or /tmp."),
    "XPP-SEC-XXE": ("security", "high", "static_risk_indicator", "XML parser configured to resolve DTDs / external entities (XML external entity risk)",
                    "Harden the XML reader/document before loading untrusted XML: set DtdProcessing to Prohibit (or "
                    "Ignore) and XmlResolver to null, so external entities and DTDs are not resolved."),
    "XPP-SEC-XCOMPANY": ("security", "medium", "static_risk_indicator", "Cross-company data access crosses the legal-entity (DataAreaId) isolation boundary",
                         "Confirm the running user is authorised to read/write across these legal entities. Restrict a "
                         "crossCompany select to the required companies (crossCompany : conCompanies), and never derive the "
                         "changeCompany() target from form, dialog, args or request values -- validate it against the "
                         "companies the user is granted."),
    "XPP-SEC-QRANGE": ("security", "high", "static_risk_indicator", "User input placed in a Query range value without SysQuery::value / queryValue escaping (query range injection)",
                       "The typed X++ query API is only safe when the range value is escaped. Wrap the value with "
                       "queryValue() / SysQuery::value() (or pass a typed, non-string value) so range operators, "
                       "wildcards and expression syntax in the input cannot widen or rewrite the query filter."),
    "XPP-SEC-DIRECTSQL": ("security", "medium", "static_risk_indicator", "Direct SQL via Connection/UserConnection bypasses the AOS data-security layer",
                          "Direct ADO-style SQL through the kernel Connection / UserConnection classes talks to the "
                          "database straight, bypassing the AOS: table and field permissions, record-level / extensible "
                          "data security (XDS) and company (DataAreaId) partitioning are not enforced. Prefer the typed "
                          "X++ query API (select / Query / QueryRun) so the AOS applies security. Use a direct connection "
                          "only after a security review, and assert SqlStatementExecutePermission at the call site."),
    "XPP-SEC-REFLECT": ("security", "high", "static_risk_indicator", "User input selects the class instantiated via reflection (SysDictClass/DictClass) -- unsafe reflection",
                        "The class instantiated by SysDictClass/DictClass.makeObject() is chosen from user input, so an "
                        "attacker can instantiate (and run the logic of) an arbitrary class. Do not build the class or "
                        "method identifier from form, dialog, args or request values; map the input through a strict "
                        "allow-list of permitted classes, or branch over fixed typed cases instead of reflecting."),
    "XPP-SEC-DESER": ("security", "high", "static_risk_indicator", "Deserialization with an unsafe .NET formatter (BinaryFormatter/NetDataContractSerializer/SoapFormatter/LosFormatter/ObjectStateFormatter)",
                      "These .NET formatters reconstruct arbitrary types recorded in the payload, so deserializing "
                      "untrusted data with them allows object injection and code execution via gadget chains. Do not "
                      "use them on data that can be influenced by a user; prefer a type-bound deserializer "
                      "(DataContractSerializer / XmlSerializer with a fixed type, or JSON into a known type)."),
    "XPP-SEC-WEAKCRYPTO": ("security", "medium", "static_risk_indicator", "Weak or broken cryptographic algorithm (MD5/SHA-1/RIPEMD, DES/3DES/RC2/RC4, or ECB mode)",
                           "A cryptographically broken hash (MD5 / SHA-1 / RIPEMD), a weak cipher (DES / 3DES / RC2 / "
                           "RC4) or ECB mode is requested through the .NET crypto classes. These no longer provide "
                           "collision resistance or confidentiality. Use SHA-256+ (or SHA-3) for integrity, AES-GCM "
                           "(or ChaCha20-Poly1305) with random nonces for encryption, and Argon2id / bcrypt / scrypt / "
                           "PBKDF2 for passwords."),
    "XPP-SEC-HARDCRED": ("security", "high", "static_risk_indicator", "Hard-coded credential passed to a .NET credential sink (set_Password / NetworkCredential)",
                         "A password is passed as a string literal to a .NET credential sink -- a set_Password(...) "
                         "property setter or a new NetworkCredential(user, \"...\"). A credential baked into source "
                         "is readable by anyone with the code and cannot be rotated without a redeploy. Read it from a "
                         "secure store (SysCredentialStore / Azure Key Vault), configuration or an environment variable "
                         "instead. (Connection strings and `password = \"...\"` assignments are already reported by "
                         "CIA's generic secrets scanner.)"),
    "XPP-SEC-WEAKRAND": ("security", "medium", "static_risk_indicator", "Security value built from a non-cryptographic PRNG (System.Random / RandomGenerate)",
                         "A security-sensitive value (token, password, salt, nonce, OTP, session id) is generated on the "
                         "same statement as a non-cryptographic PRNG -- .NET System.Random or the X++ RandomGenerate "
                         "class. Both are predictable generators seeded from the clock, so their output can be guessed; "
                         "they are fine for non-security randomness (sampling, jitter, test data) but not for anything an "
                         "attacker must not predict. Use a cryptographically secure generator -- "
                         "System.Security.Cryptography.RandomNumberGenerator (RNGCryptoServiceProvider) -- for the value."),
    "XPP-BP-006": ("error_handling", "medium", "static_risk_indicator", "Empty catch block swallows exceptions",
                   "Log, handle or rethrow; never swallow exceptions silently."),
    "XPP-BP-007": ("error_handling", "medium", "static_risk_indicator", "UpdateConflict caught without retry",
                   "At ttsLevel 0 retry with a bounded counter; inside an outer transaction rethrow (standard UpdateConflict pattern)."),
    "XPP-BP-008": ("performance", "medium", "runtime_verification_required", "crossCompany select without company filter",
                   "Restrict the companies (crosscompany : conCompanies) and verify volumes at runtime."),
    "XPP-BP-009": ("best_practice", "medium", "static_risk_indicator", "setTmp() on a persistent table buffer",
                   "Use a TempDB/InMemory table type instead of converting a regular table buffer."),
    "XPP-BP-010": ("best_practice", "low", "observation", "Leftover debugging statement (print / pause)",
                   "Remove print/pause statements before shipping; use the infolog, tracing or a breakpoint during development."),
    "XPP-BP-011": ("best_practice", "medium", "static_risk_indicator", "Hardcoded file-system path in X++",
                   "Do not hardcode a drive or UNC path. Use a configured directory, the DMF/Azure storage APIs, or a system parameter."),
    "XPP-TTS-001": ("transactions", "high", "static_risk_indicator", "Unbalanced ttsbegin/ttscommit in method",
                    "Every ttsbegin needs a matching ttscommit (or ttsabort) on all paths; keep a transaction inside one method."),
    "XPP-PERF-001": ("performance", "medium", "static_risk_indicator", "Select inside a loop (N+1 query candidate)",
                     "Use a join / exists join or a set-based statement; confirm with Trace Parser at runtime."),
    "XPP-PERF-003": ("performance", "medium", "runtime_verification_required", "Select without where clause",
                     "Add a where clause or confirm the table is small; verify with runtime telemetry."),
    "XPP-PERF-004": ("performance", "low", "static_risk_indicator", "while select without field list",
                     "Select only the fields that are used (field list)."),
    "XPP-PERF-005": ("performance", "medium", "static_risk_indicator", "Row-by-row insert/update/delete inside a loop",
                     "Use insert_recordset / update_recordset / delete_from or RecordInsertList."),
    "XPP-PERF-006": ("performance", "medium", "runtime_verification_required", "Loop inside a transaction (long-running transaction candidate)",
                     "Keep transactions short, commit in bounded batches, and verify lock duration at runtime."),
    "XPP-CPLX-001": ("code_quality", "medium", "static_risk_indicator", "High method complexity (keyword estimate)",
                     "Split the method; extract validation and posting logic."),
    "XPP-CPLX-002": ("code_quality", "low", "static_risk_indicator", "Long method", "Split into smaller, testable methods."),
    "XPP-COC-001": ("extension", "high", "static_risk_indicator", "Chain of Command wrapper does not call next()",
                    "Call next exactly once (unless the base method is [Replaceable]); otherwise standard logic is skipped."),
    "XPP-COC-002": ("extension", "medium", "static_risk_indicator", "CoC wrapper on a non-public method",
                    "Only wrap public/protected methods; private/internal members can change in platform updates."),
    "XPP-COC-003": ("extension", "medium", "static_risk_indicator", "Extension class name does not end with _Extension",
                    "The X++ compiler requires ExtensionOf classes to be named <Name>_Extension (not compiled by CIA)."),
    "XPP-COC-004": ("extension", "medium", "static_risk_indicator", "Extension class is not final",
                    "The X++ compiler requires ExtensionOf classes to be final (not compiled by CIA)."),
    "XPP-UPG-001": ("upgrade", "medium", "observation", "Many event handlers / extensions target one element",
                    "Consolidate handlers; heavy coupling to one element raises upgrade regression risk."),
    "XPP-UPG-002": ("upgrade", "low", "observation", "Model is highly coupled to standard application elements",
                    "Review the extension surface and prefer documented extension points."),
    "XPP-OVL-001": ("upgrade", "high", "confirmed_metadata_issue", "Customer model placed in a standard package (overlayering configuration)",
                    "Move customisations to an extension package; overlayering standard packages is not supported in D365 F&O."),
    "XPP-OVL-002": ("upgrade", "high", "static_risk_indicator", "Element possibly overlayering a standard element",
                    "Compare with standard metadata and convert the change to an extension."),
    # A table without an explicit PrimaryIndex still has one: the unique index with the lowest ID (normally the RecId index,
    # CreateRecIdIndex defaults to Yes). Only a table with no unique index at all and CreateRecIdIndex = No has none.
    "MD-TBL-001": ("database_design", "high", "confirmed_metadata_issue", "Table without primary index (no unique index, CreateRecIdIndex = No)",
                   "Define a unique index (normally the alternate key) and set it as PrimaryIndex, or keep the RecId index."),
    "MD-TBL-002": ("performance", "low", "runtime_verification_required", "Clustered index not set on a large table",
                   "ClusterIndex is used only for SQL optimisation; choose one that matches the main access pattern if query "
                   "statistics show a need."),
    "MD-TBL-003": ("performance", "low", "static_risk_indicator", "CacheLookup None on a Main/Group/Parameter table",
                   "Consider Found / FoundAndEmpty / EntireTable caching for master and reference data (verify at runtime)."),
    "MD-TBL-004": ("performance", "medium", "static_risk_indicator", "Relation field not covered by an index (missing index candidate)",
                   "Add an index led by the relation field if joins/lookups use it; verify with query plans at runtime."),
    "MD-TBL-005": ("database_design", "low", "observation", "Table has no alternate key", "Mark the unique business-key index as AlternateKey."),
    "MD-ENT-001": ("integration", "high", "confirmed_metadata_issue", "Public data entity without entity key",
                   "Define an entity key; OData requires a key for public entities."),
    "MD-ENT-002": ("integration", "medium", "confirmed_metadata_issue", "DMF-enabled data entity without staging table",
                   "Generate and reference the staging table (DataManagementStagingTable)."),
    "MD-LBL-001": ("best_practice", "low", "observation", "Hardcoded text in a metadata Label property", "Use label references (@LabelFile:Id)."),
    "MD-LBL-002": ("best_practice", "medium", "confirmed_metadata_issue", "Labels missing or empty in one language of a label file",
                   "Add the missing translations for this language, or remove the language file if the language is not supported."),
    "MD-LBL-003": ("best_practice", "medium", "confirmed_metadata_issue", "Label file has no translation in a required language",
                   "Add a label file in the required language (d365.required_label_languages) with every label ID translated."),
    "MD-EXT-001": ("naming", "low", "observation", "Extension element name does not follow <Base>.<Suffix>",
                   "Name extensions <BaseElement>.<ModelOrPrefix> to avoid collisions."),
    "PKG-001": ("dependencies", "medium", "static_risk_indicator", "Referenced package not in the archive and not a known standard package",
                "Add the package to source control or remove the reference; the build fails if it is unavailable."),
    "PKG-002": ("dependencies", "high", "confirmed_metadata_issue", "Circular package reference (descriptor ModuleReferences)",
                "Break the cycle by moving shared elements into a lower-level package."),
    "PKG-003": ("dependencies", "high", "static_risk_indicator", "Element references an element from a package that is not referenced",
                "Add the package to the model's ModuleReferences or remove the dependency."),
    "PKG-004": ("deployment", "high", "confirmed_metadata_issue", "Element defined in more than one package/model",
                "Keep a single definition; duplicates conflict at build/deployment."),
    "PKG-005": ("naming", "low", "observation", "Element name does not use the model's prevailing prefix", "Apply the naming prefix convention."),
    "PKG-006": ("deployment", "medium", "confirmed_metadata_issue", "Extension name collision across models",
                "Rename one of the extensions (use a model-specific suffix)."),
    "SEC-D365-001": ("security", "medium", "static_risk_indicator", "Menu item not referenced by any privilege (unprotected entry point candidate)",
                     "Add the entry point to a privilege and verify no other grant path exists."),
    "SEC-D365-002": ("security", "medium", "static_risk_indicator", "Privilege grants broad Delete/Correct access",
                     "Apply least privilege; separate maintain and delete privileges."),
    "SEC-D365-003": ("security", "medium", "static_risk_indicator", "Segregation-of-duties candidate in role",
                     "Review against business SoD rules. A full SoD assessment requires business rules and user-role assignments."),
    "SEC-D365-004": ("security", "low", "observation", "Security object not used by any role/duty in the archive", "Remove it or assign it deliberately."),
    "SEC-D365-005": ("security", "low", "observation", "Privilege assigned directly to a role (bypassing duties)", "Assign privileges through duties."),
    "SEC-D365-006": ("security", "high", "static_risk_indicator", "Segregation-of-duties conflict in role (business rule)",
                     "A single role grants both sides of a configured SoD rule. Split the access across roles or add a documented compensating control."),
    "SEC-D365-007": ("security", "high", "static_risk_indicator", "Segregation-of-duties conflict for user (business rule)",
                     "A user's assigned roles together grant both sides of a configured SoD rule. Remove one side from the user or document a compensating control."),
    "SEC-D365-008": ("security", "medium", "static_risk_indicator", "Public data entity not secured by a privilege (OData exposure)",
                     "A public (OData-exposed) data entity is not referenced by any privilege in the archive. Reference it from a "
                     "privilege's DataEntityPermissions so OData/DMF access is controlled, or confirm it should be public."),
    "SEC-D365-009": ("security", "low", "observation", "Public writable data entity (OData create/update/delete surface)",
                     "A public data entity is not IsReadOnly, so OData clients (and DMF when enabled) can create/update/delete the "
                     "underlying data. Set IsReadOnly if external writes are not intended, and ensure a privilege secures it."),
    "RPT-001": ("reporting", "low", "observation", "Report without an output menu item (unused report candidate)",
                "Confirm whether the report is still needed; remove obsolete reports."),
    "RPT-002": ("reporting", "medium", "static_risk_indicator", "Report data provider fills its temporary table row by row",
                "Use insert_recordset or RecordInsertList in processReport()."),
    "RPT-003": ("reporting", "low", "static_risk_indicator", "Report data contract without validate()",
                "Implement SysOperationValidatable.validate() to check parameters before the report runs."),
    "RPT-004": ("reporting", "low", "observation", "Duplicate report candidate (same data provider and dataset)", "Consolidate duplicated reports."),
    "RPT-005": ("reporting", "low", "static_risk_indicator", "Report data provider uses an InMemory temporary table",
                "TempDB tables are generally preferred for SSRS data providers with large or joined data (verify volumes)."),
}

KNOWN_STANDARD_METHODS = {
    "run", "validate", "validatewrite", "validatefield", "validatedelete", "insert", "update", "delete", "initvalue", "modifiedfield",
    "init", "active", "write", "close", "canclose", "closeok", "executequery", "linkactive", "create", "postprocess",
    "processreport", "prompt", "dialog", "getfromdialog", "pack", "unpack", "description", "caption", "modified", "clicked",
    "lookup", "jumpref", "reread", "research", "refresh", "initfromcusttable", "initfromvendtable", "initfromsalestable",
    "initfrompurchtable", "checkpost", "post", "posttransaction", "postjournal", "validatewritebase",
}
LARGE_TABLE_GROUPS = {"transaction", "worksheetline", "worksheetheader", "main", "transactionheader", "transactionline"}
CACHE_TABLE_GROUPS = {"main", "group", "parameter", "reference", "framework"}
FIN_TOKENS = ("ledger", "journal", "invoice", "payment", "vend", "cust", "bank", "asset", "budget", "tax", "post")
SOD_MAINTAIN = ("maintain", "create", "enter", "edit", "setup", "manage")
SOD_APPROVE = ("approve", "post", "release", "authorize", "authorise", "pay", "confirm")
DP_BASES = {"srsreportdataproviderbase", "srsreportdataproviderpreprocess", "srsreportdataproviderpreprocesstempdb"}

PROCESS_ELEMENTS: dict[str, set[str]] = {
    "General Ledger": {"LedgerJournalCheckPost", "LedgerJournalTable", "LedgerJournalTrans", "GeneralJournalAccountEntry", "GeneralJournalEntry",
                       "MainAccount", "LedgerJournalEngine", "LedgerVoucher", "LedgerJournalPost", "DimensionAttributeValueCombination"},
    "Accounts Payable": {"VendTable", "VendTrans", "VendInvoiceInfoTable", "VendInvoiceInfoLine", "PurchFormLetter_Invoice", "VendInvoiceJour",
                         "VendPaymModeTable", "VendSettlement", "VendInvoiceTrans"},
    "Accounts Receivable": {"CustTable", "CustTrans", "CustInvoiceJour", "CustInvoiceTable", "SalesFormLetter_Invoice", "CustPaymModeTable",
                            "CustCollectionLetterJour", "CustSettlement", "CustInvoiceTrans"},
    "Sales and Marketing (order to cash)": {"SalesTable", "SalesLine", "SalesFormLetter", "SalesFormLetter_Confirm", "SalesFormLetter_PackingSlip",
                                            "SalesQuotationTable", "CustConfirmJour", "CustPackingSlipJour"},
    "Procurement and Sourcing": {"PurchTable", "PurchLine", "PurchFormLetter", "PurchReqTable", "PurchReqLine", "VendPurchOrderJour",
                                 "PurchFormLetter_PurchOrder", "PurchFormLetter_PackingSlip"},
    "Inventory Management": {"InventTable", "InventTrans", "InventMovement", "InventJournalTable", "InventJournalTrans", "InventDim", "InventSum",
                             "InventUpd_Financial", "InventUpd_Physical", "InventTransOrigin"},
    "Warehouse Management": {"WHSWorkTable", "WHSWorkLine", "WHSLoadTable", "WHSShipmentTable", "WHSWorkCreate", "WHSInventStatus", "WHSLoadLine"},
    "Fixed Assets": {"AssetTable", "AssetBook", "AssetTrans", "AssetDepreciationProfile", "AssetPost", "AssetGroup"},
    "Budgeting": {"BudgetTransactionLine", "BudgetTransactionHeader", "BudgetControlConfiguration", "BudgetModel", "BudgetSource"},
    "Project Management and Accounting": {"ProjTable", "ProjInvoiceTable", "ProjJournalTable", "ProjEmplTrans", "ProjPost", "ProjCostTrans", "ProjInvoiceJour"},
    "Human Resources": {"HcmWorker", "HcmEmployment", "HcmPosition", "HcmJob", "HcmPositionWorkerAssignment"},
    "Payroll": {"PayrollPayStatement", "PayrollEarningCode", "PayrollPayCycle", "PayrollWorkerTaxRegion", "PayrollPayStatementLine"},
    "Cash and Bank Management": {"BankAccountTable", "BankAccountTrans", "BankReconciliationHeader", "BankDeposit", "BankChequeTable", "LedgerJournalTransBankAccount"},
    "Tax": {"TaxTrans", "TaxTable", "TaxGroup", "TaxCalculation", "TaxCalculationAdjustment", "TaxPost", "TaxGroupData", "TaxItemGroup"},
    "Contract Management": {"AgreementHeader", "AgreementLine", "SalesAgreementHeader", "PurchAgreementHeader", "AgreementClassification"},
    "Production Control": {"ProdTable", "ProdRoute", "ProdBOM", "ProdJournalTable", "ProdUpdStartUp", "ProdUpdReportFinished"},
    # Categories used mostly by public-sector organisations (the "_PSN"/"PSN" tables belong to the Public sector feature), named
    # by function so that a private-sector portfolio is never labelled "government". Every name is a standard table listed in
    # Microsoft's Common Data Model reference for F&O
    # (learn.microsoft.com/en-us/common-data-model/schema/core/operationscommon/tables/<area>/<group>/<table>, areas
    # finance/budget, finance/ledger, finance/accountsreceivable, professionalservices/projectmanagementandaccounting and
    # supplychain/procurementandsourcing). No name may appear in two categories: PROCESS_INDEX keeps one process per name.
    "Budget control and encumbrances": {"BudgetSourceTracking", "BudgetSourceTrackingDetail", "BudgetSourceTrackingRelievingDetail",
                                        "BudgetControlRule", "BudgetControlRuleCriteria", "BudgetCheckResultErrorWarningDetail",
                                        "PurchEncumbranceSummary", "PurchCommitmentHeader_PSN", "PurchCommitmentLine_PSN"},
    "Budget reservations": {"BudgetReservationHeader_PSN", "BudgetReservationLine_PSN", "BudgetReservationType_PSN",
                            "BudgetResLineAgreementLine_PSN"},
    "Grants and project funding": {"ProjGrant", "ProjGrantType", "ProjGrantorType", "ProjGrantMatching", "ProjFundingSource", "ProjFundingRule",
                                   "ProjFundingRuleAllocation", "ProjFundingLimit", "ProjFundingLimitTracking"},
    "Fiscal periods and year-end closing": {"LedgerClosingSheet", "LedgerClosingTable", "LedgerClosingTrans", "LedgerFiscalCloseGroup",
                                            "LedgerFiscalCloseLedgerOptions", "BudgetSourceTrackingDetailClosing", "BudgetTransactionLineClosing",
                                            "FiscalCalendarYear", "FiscalCalendarPeriod", "LedgerFiscalCalendarYear", "LedgerFiscalCalendarPeriod"},
    "Fund accounting": {"LedgerFund", "LedgerFundType", "PSNLedgerInterestDistributionRules", "PSNLedgerInterestDistributionResults",
                        "PSNTreasurerFundReportMainAccounts", "PSNTreasurerFundReportParameters"},
    "Requests for quotation and tendering": {"PurchRFQCaseTable", "PurchRFQCaseLine", "PurchRFQTable", "PurchRFQLine", "PurchRFQReplyTable",
                                             "PurchRFQReplyLine", "PurchRFQScoring", "PurchRFQAmendment", "PurchRFQPublishTable_PSN",
                                             "PurchRFQPublishLine_PSN", "PurchRFQSealedReplyTableAttachmentLink", "VendRFQJour", "VendRFQTrans"},
    "Billing codes": {"CustBillingCode", "CustBillingCodeVersion", "CustBillingCodeRate", "CustBillingClassification",
                      "CustBillingClassificationCode"},
}
PROCESS_INDEX = {name.lower(): proc for proc, names in PROCESS_ELEMENTS.items() for name in names}
STRONG_REF_KINDS = {"coc_extension", "extension_of", "event_handler", "class_extends", "table_relation", "form_datasource",
                    "entity_datasource", "query_datasource", "view_datasource", "delete_action", "table_inherits"}
CODE_REF_KINDS = {"select_table", "code_reference", "declared_type"}
_PREFIX_RE = re.compile(r"^([A-Z]{2,6})(?=[A-Z][a-z0-9])")


@dataclass
class Elem:
    file_id: int | None
    project_id: int | None
    path: str
    package: str | None
    model: str | None
    model_id: int | None
    info: ElementInfo
    units: list[CodeUnit] = field(default_factory=list)
    custom: bool = True

    @property
    def name(self) -> str:
        return self.info.name

    @property
    def etype(self) -> str:
        return self.info.element_type

    def classes(self) -> list[XClass]:
        return [c for u in self.units for c in u.classes]

    def methods(self) -> list[XMethod]:
        return [m for u in self.units for m in u.all_methods()]


def fingerprint(*parts: Any) -> str:
    return hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8", "replace")).hexdigest()[:32]


class DiagSink:
    def __init__(self, run_id: str, extra_rules: dict[str, tuple[str, str, str, str, str]] | None = None) -> None:
        self.run_id = run_id
        self.rows: list[dict[str, Any]] = []
        self._seen: set[str] = set()
        self.extra_rules = extra_rules or {}  # organisational rules (d365.custom_rules_file), same tuple shape as RULES

    def add(self, e: Elem | None, rule_id: str, message: str, line: int | None = None, evidence: str | None = None,
            severity: str | None = None, classification: str | None = None, meta: dict[str, Any] | None = None,
            artifact_type: str | None = None, artifact_name: str | None = None, package: str | None = None,
            model: str | None = None, path: str | None = None, project_id: int | None = None, source: str = "cia_static") -> None:
        cat, sev, cls, title, remediation = self.extra_rules[rule_id] if rule_id in self.extra_rules else RULES[rule_id]
        a_type = artifact_type or (e.etype if e else None)
        a_name = artifact_name or (e.name if e else None)
        p = path or (e.path if e else None)
        fp = fingerprint(rule_id, a_type, a_name, p, line, message)
        if fp in self._seen:
            return
        self._seen.add(fp)
        self.rows.append({
            "run_id": self.run_id,
            "project_id": project_id if project_id is not None else (e.project_id if e else None),
            "package_name": package or (e.package if e else None),
            "model_name": model or (e.model if e else None),
            "artifact_type": a_type,
            "artifact_name": a_name,
            "path": p,
            "line": line,
            "rule_id": rule_id,
            "category": cat,
            "severity": severity or sev,
            "source": source,
            "classification": classification or cls,
            "message": f"{title}: {message}" if message else title,
            "evidence": redact_line(evidence)[:600] if evidence else None,
            "remediation": remediation,
            "fingerprint": fp,
            "metadata_json": None if not meta else __import__("json").dumps(meta, default=str)[:4000],
        })


# --------------------------------------------------------------------------- code rules


def evaluate_code(e: Elem, sink: DiagSink, tables: dict[str, Elem], thresholds: dict[str, int]) -> None:
    for c in e.classes():
        ext = extension_target(c.attributes)
        if ext:
            if not c.name.endswith("_Extension"):
                sink.add(e, "XPP-COC-003", f"class {c.name}", line=c.line_start, evidence=f"[ExtensionOf({ext[0]} {ext[1]})] class {c.name}")
            if "final" not in c.modifiers:
                sink.add(e, "XPP-COC-004", f"class {c.name}", line=c.line_start, evidence=f"class {c.name} (modifiers: {' '.join(c.modifiers) or 'none'})")
    for m in e.methods():
        if not m.has_body:
            continue
        where = f"{m.owner or e.name}.{m.name}"
        if m.complexity > thresholds.get("very_high_complexity", 30):
            sink.add(e, "XPP-CPLX-001", f"{where} complexity {m.complexity}", line=m.line_start, severity="high",
                     meta={"complexity": m.complexity, "method": "keyword_estimate"})
        elif m.complexity > thresholds.get("high_complexity", 15):
            sink.add(e, "XPP-CPLX-001", f"{where} complexity {m.complexity}", line=m.line_start,
                     meta={"complexity": m.complexity, "method": "keyword_estimate"})
        if m.length > thresholds.get("long_function_lines", 80):
            sink.add(e, "XPP-CPLX-002", f"{where} is {m.length} lines", line=m.line_start, meta={"lines": m.length})
        for s in m.statements:
            d = s.data
            if s.kind == "select":
                table = d.get("table") or d.get("buffer")
                tinfo = tables.get((table or "").lower())
                if d.get("in_loop"):
                    sink.add(e, "XPP-PERF-001", f"{where}: select on {table} inside a loop", line=s.line,
                             evidence=f"{'while select' if d.get('is_while') else 'select'} {table} (inside loop)")
                if not d.get("any_where") and not d.get("firstonly") and not d.get("aggregate") and table:
                    group = (tinfo.info.properties.get("TableGroup") or "").lower() if tinfo else ""
                    is_tmp = bool(tinfo and tinfo.info.details.get("is_temporary"))
                    if not is_tmp:
                        if group in LARGE_TABLE_GROUPS:
                            sink.add(e, "XPP-PERF-003", f"{where}: select on {table} (TableGroup {group}) has no where clause", line=s.line,
                                     classification="static_risk_indicator", evidence=f"select {table} (no where)")
                        else:
                            sink.add(e, "XPP-PERF-003", f"{where}: select on {table} has no where clause (table size unknown)", line=s.line,
                                     severity="low", evidence=f"select {table} (no where)")
                if d.get("is_while") and not d.get("field_list") and not d.get("aggregate"):
                    sink.add(e, "XPP-PERF-004", f"{where}: while select {table} without field list", line=s.line)
                if d.get("crosscompany") and not d.get("crosscompany_filtered"):
                    sink.add(e, "XPP-BP-008", f"{where}: crossCompany select on {table}", line=s.line)
            elif s.kind == "row_op":
                call = d.get("call")
                if call in ("doinsert", "doupdate", "dodelete"):
                    sink.add(e, "XPP-BP-001", f"{where}: {d.get('buffer')}.{call}()", line=s.line)
                if call in ("skipdatamethods", "skipdatabaselog", "skipevents", "skipaosvalidation") and (d.get("arg") or "").lower() == "true":
                    sink.add(e, "XPP-BP-002", f"{where}: {d.get('buffer')}.{call}(true)", line=s.line)
                if call in ("insert", "update", "delete", "doinsert", "doupdate", "dodelete", "write") and d.get("in_loop"):
                    sink.add(e, "XPP-PERF-005", f"{where}: {d.get('buffer')}.{call}() inside a loop", line=s.line)
                if call in ("settmp",):
                    t = tables.get((d.get("table") or "").lower())
                    if t is None or not t.info.details.get("is_temporary"):
                        sink.add(e, "XPP-BP-009", f"{where}: {d.get('buffer')}.setTmp()", line=s.line)
            elif s.kind in ("update_recordset", "insert_recordset", "delete_from"):
                if s.kind != "insert_recordset" and not d.get("where"):
                    sink.add(e, "XPP-PERF-003", f"{where}: {s.kind} {d.get('table')} without where clause", line=s.line, severity="medium",
                             classification="static_risk_indicator")
            elif s.kind == "tts_summary":
                if d["begin"] != d["commit"] and not d.get("abort"):
                    sink.add(e, "XPP-TTS-001", f"{where}: ttsbegin={d['begin']} ttscommit={d['commit']}", line=m.line_start,
                             evidence=f"ttsbegin x{d['begin']}, ttscommit x{d['commit']}")
                for ln in d.get("loops_in_tts", []):
                    sink.add(e, "XPP-PERF-006", f"{where}: loop inside ttsbegin/ttscommit", line=ln)
            elif s.kind == "catch":
                if d.get("empty"):
                    sink.add(e, "XPP-BP-006", f"{where}: catch{('(' + d['type'] + ')') if d.get('type') else ''} {{ }}", line=s.line)
                if (d.get("type") or "").lower().endswith("updateconflict") and not d.get("retry"):
                    sink.add(e, "XPP-BP-007", f"{where}: catch(Exception::UpdateConflict) without retry", line=s.line)
            elif s.kind == "message":
                sink.add(e, "XPP-BP-003", f"{where}: {d['func']}(\"{d['text'][:60]}\")", line=s.line)
            elif s.kind == "debug":
                sink.add(e, "XPP-BP-010", f"{where}: {d['func']} statement", line=s.line)
            elif s.kind == "literal":
                if d["kind"] == "url":
                    sink.add(e, "XPP-BP-005", f"{where}: {redact_line(d['value'])[:120]}", line=s.line, evidence=redact_line(d["value"])[:200])
                elif d["kind"] == "path":
                    sink.add(e, "XPP-BP-011", f"{where}: {redact_line(d['value'])[:120]}", line=s.line, evidence=redact_line(d["value"])[:200])
                elif d["kind"] == "credential":
                    masked = mask_value(d["value"], "credential")
                    sink.add(e, "XPP-SEC-001", f"{where}: {d['name']} = {masked}", line=s.line, evidence=f"{d['name']} = {masked}",
                             meta={"name": d["name"], "masked": masked})
                elif d["kind"] == "company":
                    sink.add(e, "XPP-BP-004", f"{where}: compares company with \"{d['value']}\"", line=s.line)
            elif s.kind == "changecompany" and d.get("literal"):
                sink.add(e, "XPP-BP-004", f"{where}: changecompany(\"{d['literal']}\")", line=s.line)


def evaluate_metadata(e: Elem, sink: DiagSink) -> None:
    info = e.info
    label = info.properties.get("Label")
    if label and not label.startswith("@") and e.custom:
        sink.add(e, "MD-LBL-001", f"{e.etype} {e.name} Label=\"{label[:60]}\"", line=info.name_line)
    if info.is_extension and "." not in info.name and info.element_type != "AxClass":
        sink.add(e, "MD-EXT-001", f"{e.etype} {e.name}", line=info.name_line)
    if e.etype == "AxTable" and not info.details.get("is_temporary"):
        p = info.properties
        group = (p.get("TableGroup") or "").lower()
        unique = [i for i in info.details.get("indexes", []) if not i.get("allow_duplicates") and i.get("enabled", True)]
        recid_index = (p.get("CreateRecIdIndex") or "Yes").strip().lower() not in ("no", "false", "0")
        if not p.get("PrimaryIndex") and not unique and not recid_index:
            sink.add(e, "MD-TBL-001", f"table {e.name}", line=info.name_line,
                     evidence="PrimaryIndex not set, no unique index, CreateRecIdIndex = No")
        if not p.get("ClusteredIndex") and group in LARGE_TABLE_GROUPS:
            sink.add(e, "MD-TBL-002", f"table {e.name} (TableGroup {p.get('TableGroup')})", line=info.name_line,
                     evidence="ClusteredIndex property not set")
        if (p.get("CacheLookup") or "None").lower() == "none" and group in CACHE_TABLE_GROUPS:
            sink.add(e, "MD-TBL-003", f"table {e.name} (TableGroup {p.get('TableGroup')}, CacheLookup {p.get('CacheLookup') or 'None (default)'})",
                     line=info.name_line)
        idx = info.details.get("indexes", [])
        if idx and not any(i.get("alternate_key") for i in idx):
            sink.add(e, "MD-TBL-005", f"table {e.name}", line=info.name_line)
        leading = {(i.get("fields") or [None])[0] for i in idx if i.get("fields")}
        for r in info.details.get("relations", []):
            for c in r.get("constraints", []):
                f = c.get("field")
                if f and f not in leading and f.lower() not in ("dataareaid", "partition", "recid"):
                    sink.add(e, "MD-TBL-004", f"table {e.name}: relation {r.get('name')} field {f} -> {r.get('related_table')}",
                             line=info.name_line, meta={"relation": r.get("name"), "field": f})
    if e.etype in ("AxDataEntityView", "AxCompositeDataEntityView"):
        p = info.properties
        if (p.get("IsPublic") or "").lower() == "yes" and not info.details.get("keys") and not p.get("PrimaryKey"):
            sink.add(e, "MD-ENT-001", f"entity {e.name}", line=info.name_line)
        if (p.get("DataManagementEnabled") or "").lower() == "yes" and not p.get("DataManagementStagingTable"):
            sink.add(e, "MD-ENT-002", f"entity {e.name}", line=info.name_line)


# ----------------------------------------------------------------------- extension audit


def classify_extensions(elems: list[Elem]) -> list[dict[str, Any]]:
    """One row per extension-type customisation: class extension/CoC, event handlers, metadata extensions."""
    out: list[dict[str, Any]] = []
    for e in elems:
        if e.info.is_extension and e.etype != "AxClass":
            kind = {"AxTableExtension": "table_extension", "AxFormExtension": "form_extension", "AxDataEntityViewExtension": "data_entity_extension",
                    "AxEnumExtension": "enum_extension", "AxEdtExtension": "edt_extension", "AxQuerySimpleExtension": "query_extension",
                    "AxQueryExtension": "query_extension", "AxMenuExtension": "menu_extension",
                    "AxSecurityRoleExtension": "security_extension", "AxSecurityDutyExtension": "security_extension",
                    "AxSecurityPrivilegeExtension": "security_extension"}.get(e.etype, "metadata_extension")
            out.append({"kind": kind, "element": e, "target_type": e.info.target_type, "target": e.info.extends_target, "member": None,
                        "line": e.info.name_line, "detail": e.etype})
        for c in e.classes():
            ext = extension_target(c.attributes)
            if ext:
                wrappers = [m.name for m in c.methods if m.calls_next]
                out.append({"kind": "chain_of_command" if wrappers else "class_extension", "element": e, "target_type": ext[0],
                            "target": ext[1], "member": ext[2], "line": c.line_start,
                            "detail": f"{len(wrappers)} CoC wrapper(s): {', '.join(wrappers[:8])}" if wrappers else "class extension (new members only)"})
        for m in e.methods():
            for h in handler_targets(m.attributes):
                out.append({"kind": "event_handler", "element": e, "target_type": h["target_type"], "target": h["target"], "member": h["member"],
                            "line": h["line"], "detail": f"{h['handler']} {e.name}.{m.name}" + (f" on {h['event']}" if h.get("event") else "")})
    return out


def evaluate_extensions(elems: list[Elem], sink: DiagSink, by_name: dict[tuple[str, str], list[Elem]], ext_rows: list[dict[str, Any]],
                        archive_names: set[str]) -> None:
    # CoC wrappers that do not call next
    for e in elems:
        for c in e.classes():
            ext = extension_target(c.attributes)
            if not ext:
                continue
            target_elems = by_name.get((ext[0], ext[1].lower()), [])
            target_methods: dict[str, XMethod] = {}
            for te in target_elems:
                for tm in te.methods():
                    target_methods[tm.name.lower()] = tm
            for m in c.methods:
                if not m.has_body or m.is_static and m.name.lower() in ("construct", "new"):
                    continue
                low = m.name.lower()
                is_wrapper = low in target_methods or (low in KNOWN_STANDARD_METHODS and not target_elems)
                replaceable = any(a.name.lower() == "replaceable" for a in m.attributes)
                if is_wrapper and not m.calls_next and not replaceable:
                    conf = "high" if low in target_methods else "medium"
                    sink.add(e, "XPP-COC-001", f"{c.name}.{m.name} wraps {ext[1]}.{m.name} without next()", line=m.line_start,
                             evidence=f"[ExtensionOf({ext[1]})] {c.name}.{m.name}: no 'next {m.name}(...)' call",
                             meta={"confidence": conf, "basis": "target method found in archive" if conf == "high" else "known standard method name"})
                tm = target_methods.get(low)
                if tm is not None and m.calls_next and ({"private", "internal"} & set(tm.modifiers)):
                    sink.add(e, "XPP-COC-002", f"{c.name}.{m.name} wraps {'/'.join(set(tm.modifiers) & {'private', 'internal'})} method", line=m.line_start)
    # coupling: many handlers/extensions on one element
    per_target: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for r in ext_rows:
        if r.get("target"):
            per_target[(r.get("target_type") or "?", r["target"])].append(r)
    for (ttype, target), rows in per_target.items():
        if len(rows) > 5:
            first = rows[0]["element"]
            sink.add(first, "XPP-UPG-001", f"{len(rows)} extensions/handlers target {ttype} {target}", line=rows[0].get("line"),
                     artifact_type=ttype, artifact_name=target, meta={"sources": sorted({r['element'].name for r in rows})[:30]})
    # model coupling to standard elements
    per_model: dict[str, set[str]] = defaultdict(set)
    model_elem: dict[str, Elem] = {}
    for r in ext_rows:
        tgt = r.get("target")
        if tgt and tgt.lower() not in archive_names:
            key = f"{r['element'].package}/{r['element'].model}"
            per_model[key].add(tgt)
            model_elem.setdefault(key, r["element"])
    for key, targets in per_model.items():
        if len(targets) > 25:
            e = model_elem[key]
            sink.add(e, "XPP-UPG-002", f"model {key} extends/handles {len(targets)} standard elements", artifact_type="Model",
                     artifact_name=key, line=None, meta={"targets": sorted(targets)[:50]})


# ------------------------------------------------------------------------- security audit


def security_graph(elems: list[Elem]) -> dict[str, Any]:
    roles: dict[str, dict[str, Any]] = {}
    duties: dict[str, dict[str, Any]] = {}
    privs: dict[str, dict[str, Any]] = {}
    for e in elems:
        nm = e.info.extends_target if e.info.is_extension else e.name
        if e.etype in ("AxSecurityRole", "AxSecurityRoleExtension"):
            r = roles.setdefault(nm, {"duties": set(), "privileges": set(), "sub_roles": set(), "elems": []})
            r["duties"].update(e.info.details.get("duties", []))
            r["privileges"].update(e.info.details.get("privileges", []))
            r["sub_roles"].update(e.info.details.get("sub_roles", []))
            r["elems"].append(e)
        elif e.etype in ("AxSecurityDuty", "AxSecurityDutyExtension"):
            d = duties.setdefault(nm, {"privileges": set(), "elems": []})
            d["privileges"].update(e.info.details.get("privileges", []))
            d["elems"].append(e)
        elif e.etype == "AxSecurityPrivilege":
            privs[nm] = {"permissions": e.info.details.get("permissions", []), "elem": e}
    return {"roles": roles, "duties": duties, "privileges": privs}


def evaluate_security(elems: list[Elem], sink: DiagSink, graph: dict[str, Any]) -> None:
    roles, duties, privs = graph["roles"], graph["duties"], graph["privileges"]
    referenced_entry: set[str] = set()
    for p in privs.values():
        for perm in p["permissions"]:
            if perm.get("object"):
                referenced_entry.add(perm["object"].lower())
    models_with_security = {(e.package, e.model) for e in elems if e.etype.startswith("AxSecurity")}
    for e in elems:
        if e.etype in ("AxMenuItemDisplay", "AxMenuItemAction", "AxMenuItemOutput") and e.custom:
            if e.name.lower() not in referenced_entry and (e.package, e.model) in models_with_security:
                sink.add(e, "SEC-D365-001", f"{e.etype} {e.name} is not an entry point of any privilege in the archive", line=e.info.name_line,
                         meta={"note": "only privileges present in the archive were considered"})
    for pname, p in privs.items():
        broad = [perm for perm in p["permissions"] if (perm.get("grant") or {}).get("Delete") == "Allow" or (perm.get("grant") or {}).get("Correct") == "Allow"]
        fin = [perm for perm in broad if any(h in (perm.get("object") or "").lower() for h in FINANCIAL_HINTS)]
        if len(broad) >= 2 or fin:
            sink.add(p["elem"], "SEC-D365-002", f"privilege {pname} grants Delete/Correct on {len(broad)} object(s)"
                     + (f" incl. financial objects {', '.join(sorted({x['object'] for x in fin})[:5])}" if fin else ""),
                     line=p["elem"].info.name_line, meta={"objects": [x.get("object") for x in broad][:30]})
    for rname, r in roles.items():
        items = {d.lower() for d in r["duties"]} | {p.lower() for p in r["privileges"]}
        maintain = sorted(i for i in items if any(t in i for t in SOD_MAINTAIN))
        approve = sorted(i for i in items if any(t in i for t in SOD_APPROVE))
        if maintain and approve and r["elems"]:
            sink.add(r["elems"][0], "SEC-D365-003", f"role {rname} combines {', '.join(maintain[:3])} with {', '.join(approve[:3])}",
                     line=r["elems"][0].info.name_line, artifact_name=rname,
                     meta={"note": "Name-based candidate. A complete SoD assessment requires business SoD rules and user-role assignment data, "
                                   "which are not part of a source archive.", "maintain": maintain, "approve": approve})
        if r["privileges"] and r["elems"]:
            sink.add(r["elems"][0], "SEC-D365-005", f"role {rname} has direct privileges {', '.join(sorted(r['privileges'])[:5])}",
                     line=r["elems"][0].info.name_line, artifact_name=rname)
    if roles or duties:
        used_privs = {p.lower() for d in duties.values() for p in d["privileges"]} | {p.lower() for r in roles.values() for p in r["privileges"]}
        for pname, p in privs.items():
            if pname.lower() not in used_privs and p["elem"].custom:
                sink.add(p["elem"], "SEC-D365-004", f"privilege {pname} is not used by any duty or role in the archive", line=p["elem"].info.name_line)
        used_duties = {d.lower() for r in roles.values() for d in r["duties"]}
        if roles:
            for dname, d in duties.items():
                if dname.lower() not in used_duties and d["elems"] and not d["elems"][0].info.is_extension:
                    sink.add(d["elems"][0], "SEC-D365-004", f"duty {dname} is not used by any role in the archive", line=d["elems"][0].info.name_line)


def evaluate_odata_exposure(elems: list[Elem], sink: DiagSink, graph: dict[str, Any]) -> dict[str, Any]:
    """OData / data-entity exposure analysis. A public data entity is exposed over OData (and over DMF when
    DataManagementEnabled); CIA flags a public **custom** entity that no privilege secures (SEC-D365-008) and a
    public **writable** entity (SEC-D365-009). Only the security metadata present in the archive is considered."""
    summary = {"public_entities": 0, "unsecured": 0, "writable": 0, "dmf": 0}
    # Entities referenced (secured) by any privilege, via its DataEntityPermissions.
    secured: set[str] = set()
    for e in elems:
        if e.etype == "AxSecurityPrivilege":
            for ttype, target, kind, _meta in e.info.refs:
                if kind == "privilege_data_entity" and target:
                    secured.add(target.lower())
    security_present = bool(graph.get("privileges") or graph.get("roles") or graph.get("duties"))
    for e in elems:
        if e.etype not in ("AxDataEntityView", "AxCompositeDataEntityView") or not e.custom:
            continue
        props = e.info.properties
        if (props.get("IsPublic") or "").lower() != "yes":
            continue
        summary["public_entities"] += 1
        read_only = (props.get("IsReadOnly") or "").lower() == "yes"
        dmf = (props.get("DataManagementEnabled") or "").lower() == "yes"
        if dmf:
            summary["dmf"] += 1
        public_name = props.get("PublicCollectionName") or props.get("PublicEntityName") or e.name
        if security_present and e.name.lower() not in secured:
            summary["unsecured"] += 1
            sink.add(e, "SEC-D365-008",
                     f"public data entity {e.name} (OData: {public_name}) is not referenced by any privilege in the archive"
                     + (" and is DMF-enabled" if dmf else ""),
                     line=e.info.name_line, artifact_name=e.name,
                     meta={"public_name": public_name, "read_only": read_only, "dmf": dmf,
                           "note": "Exposed over OData; only privileges present in the archive were considered — a standard "
                                   "privilege outside the archive may still secure it."})
        if not read_only:
            summary["writable"] += 1
            sink.add(e, "SEC-D365-009",
                     f"public data entity {e.name} (OData: {public_name}) is writable (not IsReadOnly)"
                     + (" and DMF-enabled (bulk import surface)" if dmf else ""),
                     line=e.info.name_line, artifact_name=e.name,
                     meta={"public_name": public_name, "dmf": dmf,
                           "note": "Public, writable data entities are an OData create/update/delete surface. Confirm external "
                                   "write access is intended and secured by an appropriate privilege."})
    return summary


# ------------------------------------------------------------------- X++ dynamic-code taint (SQL injection + code injection)

_SQL_SINK_RE = re.compile(r"\.\s*(executeQuery|executeUpdate)\s*\(", re.IGNORECASE)
# Dynamic X++ compiled and run at runtime: runBuf/evalBuf (also Global::runBuf) -> arbitrary code execution.
_EXEC_SINK_RE = re.compile(r"\b(runBuf|evalBuf)\s*\(", re.IGNORECASE)
# OS command execution from X++: WinAPI(Server)::createProcess / shellExecute and .NET Process::Start. The
# command line (and, for Process::Start, its arguments) is scanned, so these are matched as "all args".
_CMD_SINK_RE = re.compile(
    r"\b(WinAPIServer|WinAPI)\s*::\s*(createProcess|shellExecute)\s*\(|"
    r"\bSystem\.Diagnostics\.Process\s*::\s*(Start)\s*\(", re.IGNORECASE)
# File path opened/created from X++: the X++ IO classes and the .NET System.IO surface. The first argument is
# the path, so a path built from user input is a path-traversal candidate.
_PATH_SINK_RE = re.compile(
    r"\bnew\s+(TextIo|BinaryIo|CommaTextIo|CommaIo|AsciiIo)\s*\(|"
    r"\bSystem\.IO\.(File|Directory|StreamReader|StreamWriter|FileStream)\s*::\s*\w+\s*\(|"
    r"\bnew\s+System\.IO\.(StreamReader|StreamWriter|FileStream)\s*\(", re.IGNORECASE)
# Outbound HTTP from X++ via the .NET networking surface: System.Net.(Http)WebRequest::Create, the WebClient
# download/upload methods, and the HttpClient async methods. The URL is the first argument, so a URL built from
# (or directly supplied as) user input is a server-side request forgery candidate.
_SSRF_SINK_RE = re.compile(
    r"\bSystem\.Net\.(?:Http)?WebRequest\s*::\s*Create\s*\(|"
    r"\.\s*(DownloadString|DownloadData|DownloadFile|OpenRead|UploadString|UploadData|UploadFile)\s*\(|"
    r"\.\s*(GetAsync|GetStringAsync|GetByteArrayAsync|GetStreamAsync|PostAsync|PutAsync|DeleteAsync|SendAsync)\s*\(",
    re.IGNORECASE)
# LDAP / Active Directory search filter from X++ via the .NET DirectoryServices surface: the DirectorySearcher
# constructor (the filter is a constructor argument) and the set_Filter(...) property setter. A filter built by
# concatenating / strFmt-ing user input is an LDAP-injection candidate. The whole argument list is scanned (for the
# two-arg `new DirectorySearcher(entry, filter)` shape the filter is the second argument).
_LDAP_SINK_RE = re.compile(
    r"\bnew\s+(?:System\.DirectoryServices\.)?(DirectorySearcher)\s*\(|\.\s*(set_Filter)\s*\(", re.IGNORECASE)
# HTML output sinks reachable from X++: a FormHtmlControl / HtmlControl HTML setter (setHtml / set_Html) or a
# managed DOM HTML setter (set_InnerHtml), and a raw write to a .NET HTTP response (Response.Write / BinaryWrite).
# User input written as HTML through one of these without encoding is a cross-site-scripting candidate. The single
# argument carries the markup, and a getter passed directly (not only a concatenated one) is itself XSS, so
# ``direct_source`` is set -- the whole value being attacker-controlled is the classic reflected-XSS shape.
_XSS_SINK_RE = re.compile(
    r"\.\s*(set_?Html|set_?InnerHtml)\s*\("                           # X++/.NET HTML-control / DOM HTML setter
    r"|\b([A-Za-z_]*Response\s*\.\s*(?:Write|BinaryWrite))\s*\(",     # raw write to an HTTP response
    re.IGNORECASE)
# XPath query evaluated from X++ via the System.Xml surface: XmlNode/XmlDocument/XPathNavigator SelectNodes() /
# SelectSingleNode(). The XPath expression is the first argument; an expression built from (or supplied directly
# as) user input is an XPath-injection candidate.
_XPATH_SINK_RE = re.compile(r"\.\s*(SelectNodes|SelectSingleNode)\s*\(", re.IGNORECASE)
# Open-redirect sinks reachable from X++: a raw HTTP redirect (Response.Redirect) or the RedirectLocation setter.
# A redirect target taken from user input lets an attacker choose the destination (phishing / token leakage).
_REDIRECT_SINK_RE = re.compile(
    r"\.\s*(set_RedirectLocation)\s*\(|\b([A-Za-z_]*Response\s*\.\s*Redirect)\s*\(", re.IGNORECASE)
# E-mail header sinks: SysMailerMessageBuilder (addTo / addCc / addBcc / setSubject / setFrom / setReplyTo) and the
# .NET MailMessage header setters (set_Subject / set_To / set_From / set_Cc / set_Bcc). A header value taken from
# user input can carry CR/LF that injects extra SMTP headers into the message.
_MAILHEADER_SINK_RE = re.compile(
    r"\.\s*(addTo|addCc|addBcc|setSubject|setFrom|setReplyTo|set_Subject|set_To|set_From|set_Cc|set_Bcc)\s*\(",
    re.IGNORECASE)
# Log sinks reachable from X++: the global infolog entry points (info / warning / error / checkFailed), the
# `infolog.add(...)` method and `Debug::printDebug(...)`. A log line built from user input that is not neutralised
# for CR/LF lets an attacker forge extra log entries (log injection / forging). The message is the dynamic
# argument; a value built from (or supplied directly as) user input is a candidate.
_LOGINJECT_SINK_RE = re.compile(
    r"\b(info|warning|error|checkFailed)\s*\("
    r"|\b(infolog\s*\.\s*add)\s*\("
    r"|\b(Debug\s*::\s*printDebug)\s*\(", re.IGNORECASE)
# Format-string sinks: the X++ `strFmt(fmt, ...)` and the .NET `String::Format(fmt, ...)`. The *first* argument is
# the format string; a format string built from (or supplied directly as) user input is an uncontrolled
# format-string bug (CWE-134) -- the attacker chooses the placeholders. Input passed as a format *argument*
# (`strFmt("%1", userValue)`) is the correct, safe usage and is not flagged (only the first argument is scanned).
_FORMATSTR_SINK_RE = re.compile(r"\b(strFmt)\s*\(|\b(String\s*::\s*Format)\s*\(", re.IGNORECASE)
# High-precision X++ user-input getters (form controls, dialogs, args, web/OData requests); their presence in
# the dynamic chain marks a data-flow (tainted) hit rather than a bare dynamic-code pattern.
_XPP_SOURCES = ("valuestr(", "args.parm(", "args.parmobject(", "args().parm", ".parmstring(", "webrequest",
                "httprequest", "httpcontext", ".queryvalue(", ".getparameter(", ".urldecode(", "formstringcontrol",
                "dialogfield", ".parmrequest")


# A string literal (kept verbatim) OR a // or /* */ comment (blanked). Ordering the string alternative first makes
# the scan string-aware: a // or /* that falls inside a string literal (e.g. the `//` of a http:// URL) is consumed
# as part of the string and never mistaken for the start of a comment.
_XPP_STR_OR_COMMENT_RE = re.compile(
    r"(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')"  # group 1: a string literal
    r"|(//[^\n]*|/\*.*?\*/)",                     # group 2: a line or block comment
    re.S)


def _blank_xpp_comments(t: str) -> str:
    """Blank // and /* */ comments (keeping length and newlines) so they cannot trip the dynamic-code scan.
    String-aware: a // or /* inside a string literal (such as a ``http://`` URL) is left intact."""
    def repl(m: re.Match[str]) -> str:
        if m.group(1) is not None:
            return m.group(1)  # string literal: keep verbatim
        return re.sub(r"[^\n]", " ", m.group(2))  # comment: blank, preserve newlines
    return _XPP_STR_OR_COMMENT_RE.sub(repl, t)


def _blank_xpp_strings(t: str) -> str:
    """Blank the contents of "..." / '...' (keep the quotes and length) so concatenation of non-literals is visible."""
    return re.sub(r"\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*'", lambda m: m.group()[0] + " " * (len(m.group()) - 2) + m.group()[-1], t)


def _xpp_arg(text: str, open_idx: int) -> str:
    depth = 0
    for i in range(open_idx, len(text)):
        if text[i] == "(":
            depth += 1
        elif text[i] == ")":
            depth -= 1
            if depth == 0:
                return text[open_idx + 1:i]
    return text[open_idx + 1:]


def _xpp_dynamic(stripped_arg: str) -> bool:
    """An argument is 'dynamic' when it strFmt()s with arguments or concatenates a non-literal (strings blanked)."""
    if re.search(r"\bstrFmt\s*\(", stripped_arg, re.I) and "," in stripped_arg:
        return True
    return bool(re.search(r"\+\s*[A-Za-z_]", stripped_arg) or re.search(r"[A-Za-z_]\w*\s*\+", stripped_arg))


def _first_arg(arg: str) -> str:
    """The first comma-separated argument at top-level paren/bracket depth. runBuf(source, params...) and the SQL
    sinks alike carry the built code/SQL string as their first argument; later parameters must not be scanned."""
    depth = 0
    for i, ch in enumerate(arg):
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        elif ch == "," and depth == 0:
            return arg[:i]
    return arg


def _sink_name(m: re.Match[str]) -> str:
    """The method/API name from whichever alternative of a sink regex matched."""
    groups = [g for g in m.groups() if g]
    if len(groups) >= 2:  # e.g. ("WinAPI", "createProcess") -> "WinAPI::createProcess"
        return "::".join(groups[-2:])
    return groups[0] if groups else m.group(0).strip("( ")


def _eval_expr(raw: str, blanked: str, direct_source: bool) -> tuple[bool, bool]:
    """Classify one candidate sink-argument expression as ``(flagged, tainted)``.

    ``blanked`` has string contents removed (so concatenation of non-literals is visible); ``raw`` keeps them (so
    a user-input getter is still detectable). A value is *flagged* when it is dynamically built (concat / strFmt)
    or, with ``direct_source``, when a user-input getter is passed directly as the whole argument -- the SSRF
    shape, where the entire URL is attacker-controlled without any concatenation. It is *tainted* (higher,
    data-flow confidence) when a known getter feeds it; a flagged-but-not-tainted value is a dynamic-code pattern."""
    has_source = any(s in raw.lower() for s in _XPP_SOURCES)
    if _xpp_dynamic(blanked):
        return True, has_source
    if direct_source and has_source:
        return True, True
    return False, False


def _find_dynamic_calls(text: str, sink_re: re.Pattern[str], all_args: bool = False,
                        direct_source: bool = False) -> list[dict[str, Any]]:
    """Find X++ calls whose code/SQL/command/path/URL argument is built dynamically, within one source block
    (intra-method, text-based). Returns one dict per sink: {line, tainted, sink}. `tainted` is True when a known
    user-input getter (form control, dialog, args, web/OData request) feeds the argument (data-flow); otherwise it
    is a dynamic-code pattern (still a risk). With ``all_args`` the whole argument list is scanned (for
    process-start sinks, where the injected value is often the *arguments* parameter, not the first). With
    ``direct_source`` a getter passed directly as the argument is also a hit (for SSRF, a fully input-controlled
    URL)."""
    out: list[dict[str, Any]] = []
    code = _blank_xpp_comments(text)
    sstr = _blank_xpp_strings(code)
    pick = (lambda s: s) if all_args else _first_arg
    for m in sink_re.finditer(code):
        method = _sink_name(m)
        arg_raw = pick(_xpp_arg(code, m.end() - 1))
        arg_str = pick(_xpp_arg(sstr, m.end() - 1))
        flagged, tainted = _eval_expr(arg_raw, arg_str, direct_source)
        if not flagged:
            bare = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*", arg_str)
            if bare:
                var = re.escape(bare.group(1))
                # The assignment to `var` nearest *before* this sink, in flow order. Taking only the nearest
                # preceding assignment (not any in the block) keeps same-named locals in other methods of the
                # same element from conflating, and models a later safe reassignment overriding an earlier build.
                pat = rf"\b{var}\s*\+?=\s*([^;]*);"
                assigns = [(a.start(), a.group(1)) for a in re.finditer(pat, sstr) if a.start() < m.start()]
                assigns_raw = {a.start(): a.group(1) for a in re.finditer(pat, code)}
                if assigns:
                    pos, rhs = max(assigns, key=lambda t: t[0])
                    flagged, tainted = _eval_expr(assigns_raw.get(pos, rhs), rhs, direct_source)
        if flagged:
            out.append({"line": code.count("\n", 0, m.start()) + 1, "tainted": tainted, "sink": method})
    return out


def find_dynamic_sql(text: str) -> list[dict[str, Any]]:
    """Dynamic SQL reaching executeQuery/executeUpdate (SQL injection). See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _SQL_SINK_RE)


def find_dynamic_exec(text: str) -> list[dict[str, Any]]:
    """Dynamically built X++ reaching runBuf/evalBuf (runtime code compilation = code injection). See
    `_find_dynamic_calls`. This is the form/dialog/args -> dynamic-X++ taint path."""
    return _find_dynamic_calls(text, _EXEC_SINK_RE)


def find_dynamic_cmd(text: str) -> list[dict[str, Any]]:
    """Dynamically built OS command reaching WinAPI::createProcess / shellExecute / .NET Process::Start
    (command injection). The whole argument list is scanned (the command *arguments* are a common injection
    point). See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _CMD_SINK_RE, all_args=True)


def find_dynamic_path(text: str) -> list[dict[str, Any]]:
    """Dynamically built file path reaching an X++/`.NET` IO constructor or `System.IO` call (path traversal).
    See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _PATH_SINK_RE)


def find_dynamic_ssrf(text: str) -> list[dict[str, Any]]:
    """A URL built from (or supplied directly as) user input reaching a .NET HTTP client call from X++
    (System.Net.WebRequest::Create, WebClient download/upload, HttpClient GetAsync/PostAsync/...) -> server-side
    request forgery. ``direct_source`` is set because an entirely input-controlled URL is the classic SSRF shape.
    See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _SSRF_SINK_RE, direct_source=True)


def find_dynamic_ldap(text: str) -> list[dict[str, Any]]:
    """An LDAP/AD search filter built from user input reaching a .NET DirectorySearcher from X++ (the
    DirectorySearcher constructor or the set_Filter(...) setter) -> LDAP injection. The whole argument list is
    scanned (``all_args``) so the filter is caught whether it is the sole argument, the second constructor argument
    (`new DirectorySearcher(entry, filter)`), or the setter argument. See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _LDAP_SINK_RE, all_args=True)


def find_dynamic_xss(text: str) -> list[dict[str, Any]]:
    """User input written as HTML without encoding from X++ (a FormHtmlControl / HtmlControl setHtml()/set_Html()
    or set_InnerHtml() setter, or a raw Response.Write/BinaryWrite) -> cross-site scripting. ``direct_source`` is
    set because a user-input getter written directly as HTML (not only a concatenated string) is itself reflected
    XSS. See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _XSS_SINK_RE, direct_source=True)


def find_dynamic_xpath(text: str) -> list[dict[str, Any]]:
    """An XPath expression built from user input reaching SelectNodes()/SelectSingleNode() from X++ (the System.Xml
    surface) -> XPath injection. ``direct_source`` is set because an XPath taken wholly from an input getter (not
    only a concatenated one) is itself injection. See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _XPATH_SINK_RE, direct_source=True)


def find_dynamic_redirect(text: str) -> list[dict[str, Any]]:
    """A redirect target built from (or supplied directly as) user input reaching Response.Redirect() /
    set_RedirectLocation() from X++ -> open redirect. ``direct_source`` is set because an open redirect is
    classically a URL taken wholly from input. See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _REDIRECT_SINK_RE, direct_source=True)


def find_dynamic_mailheader(text: str) -> list[dict[str, Any]]:
    """A user-input value placed into an e-mail header (SysMailerMessageBuilder addTo/addCc/addBcc/setSubject/
    setFrom/setReplyTo or a .NET MailMessage header setter) from X++ -> SMTP header injection. ``direct_source`` is
    set because a getter passed directly as a header value (carrying CR/LF) is the classic header-injection shape.
    See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _MAILHEADER_SINK_RE, direct_source=True)


def find_dynamic_loginject(text: str) -> list[dict[str, Any]]:
    """A user-input value written to an X++ log sink (info / warning / error / checkFailed, infolog.add or
    Debug::printDebug) from X++ -> log injection / forging. ``all_args`` is set because the logged message is often
    not the first argument (``infolog.add(SysInfologEnum::Info, msg)``); ``direct_source`` because a getter logged
    directly (carrying CR/LF) is the classic log-forging shape. See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _LOGINJECT_SINK_RE, all_args=True, direct_source=True)


def find_dynamic_formatstr(text: str) -> list[dict[str, Any]]:
    """A user-input value used as the *format string* (first argument) of strFmt() / String::Format() from X++ ->
    uncontrolled format string (CWE-134). Only the first argument is scanned, so input passed as a format *argument*
    (``strFmt("%1", userValue)``) -- the correct usage -- is not flagged; ``direct_source`` because a getter passed
    directly as the format is the classic shape. See `_find_dynamic_calls`."""
    return _find_dynamic_calls(text, _FORMATSTR_SINK_RE, direct_source=True)


# (finder, category, CWE, rule_id) for every X++ dynamic-code injection family, in report order.
_XPP_INJECTION_SPECS: tuple[tuple[Any, str, str, str], ...] = (
    (find_dynamic_sql, "sql_injection", "CWE-89", "XPP-SEC-SQLI"),
    (find_dynamic_exec, "code_injection", "CWE-94", "XPP-SEC-EXEC"),
    (find_dynamic_cmd, "command_injection", "CWE-78", "XPP-SEC-CMDI"),
    (find_dynamic_path, "path_traversal", "CWE-22", "XPP-SEC-PATH"),
    (find_dynamic_ssrf, "ssrf", "CWE-918", "XPP-SEC-SSRF"),
    (find_dynamic_ldap, "ldap_injection", "CWE-90", "XPP-SEC-LDAP"),
    (find_dynamic_xss, "xss", "CWE-79", "XPP-SEC-XSS"),
    (find_dynamic_xpath, "xpath_injection", "CWE-643", "XPP-SEC-XPATH"),
    (find_dynamic_redirect, "open_redirect", "CWE-601", "XPP-SEC-REDIRECT"),
    (find_dynamic_mailheader, "email_injection", "CWE-93", "XPP-SEC-MAILHEADER"),
    (find_dynamic_loginject, "log_injection", "CWE-117", "XPP-SEC-LOGINJECT"),
    (find_dynamic_formatstr, "format_string", "CWE-134", "XPP-SEC-FORMATSTR"),
)


def find_xpp_injections(text: str) -> list[dict[str, Any]]:
    """Every X++ dynamic-code injection candidate (SQL / code / command / path / SSRF / LDAP / XSS / XPath /
    open-redirect / e-mail-header / log / format-string) in one source block, each
    as {line, tainted, sink, category, cwe, rule_id, basis, detection}. `basis` is ``data_flow`` for a tainted
    (user-input) hit and ``pattern`` otherwise; `detection` (= tainted here) marks the high-confidence hits the
    benchmark scores. Used by the D365 phase to raise `XPP-SEC-*`."""
    out: list[dict[str, Any]] = []
    for finder, category, cwe, rule_id in _XPP_INJECTION_SPECS:
        for hit in finder(text):
            out.append({**hit, "category": category, "cwe": cwe, "rule_id": rule_id,
                        "basis": "data_flow" if hit["tainted"] else "pattern", "detection": hit["tainted"]})
    return out


# Unsafe XML parser configuration (XXE, CWE-611): DTD processing set to Parse, or an XmlResolver left non-null,
# enables external-entity / DTD resolution. The hardened form is DtdProcessing::Prohibit/Ignore and
# XmlResolver = null. `=(?!=)` matches an assignment but not an `==` comparison; `set_...(` matches the setter.
_XXE_DTD_RE = re.compile(r"\b(?:set_)?DtdProcessing\s*(?:\(|=(?!=))", re.IGNORECASE)
_XXE_RESOLVER_RE = re.compile(r"\b(?:set_)?XmlResolver\s*(?:\(|=(?!=))", re.IGNORECASE)


def _config_value(text: str, idx: int) -> str:
    """The configured value at a setter/assignment: the balanced ``(...)`` argument when ``text[idx]`` is ``(``,
    otherwise the right-hand side from the ``=`` up to the next ``;``."""
    if idx < len(text) and text[idx] == "(":
        return _xpp_arg(text, idx)
    semi = text.find(";", idx)
    return text[idx + 1:semi if semi != -1 else len(text)]


def find_xpp_xxe(text: str) -> list[dict[str, Any]]:
    """Unsafe XML parser configuration in one source block (XXE candidates): a reader/document whose DTD
    processing is set to Parse, or whose XmlResolver is set to a non-null resolver -- either enables external
    entity resolution. Comment/string-aware, element-scoped text analysis; each hit is a static-risk *candidate*,
    not proof untrusted XML is parsed. Returned in the same enriched shape as the injection finders
    (basis=``pattern``, detection=True) so the D365 phase and benchmark treat it uniformly."""
    code = _blank_xpp_comments(text)
    out: list[dict[str, Any]] = []

    def _add(line: int, sink: str) -> None:
        out.append({"line": line, "tainted": False, "sink": sink, "category": "xxe", "cwe": "CWE-611",
                    "rule_id": "XPP-SEC-XXE", "basis": "pattern", "detection": True})

    for m in _XXE_DTD_RE.finditer(code):
        low = _config_value(code, m.end() - 1).lower()
        if "parse" in low and "prohibit" not in low and "ignore" not in low:
            _add(code.count("\n", 0, m.start()) + 1, "DtdProcessing")
    for m in _XXE_RESOLVER_RE.finditer(code):
        low = _config_value(code, m.end() - 1).strip().lower()
        if low and low != "null":
            _add(code.count("\n", 0, m.start()) + 1, "XmlResolver")
    return out


# Cross-company access crosses the D365 legal-entity (DataAreaId) isolation boundary. Two shapes are flagged:
#  - a ``crossCompany`` select not restricted to a specific company set reads every legal entity the running user
#    can see (an isolation *pattern* candidate -- cross-company access is sometimes authorised);
#  - ``changeCompany(x)`` switches the data partition, and when ``x`` derives from a user-input getter the caller
#    chooses which company's data is read/written (a stronger, data-flow isolation bypass).
# A ``crossCompany : <container>`` restriction, or a ``dataAreaId`` filter in the statement, is treated as safe;
# a literal ``changeCompany("USMF")`` is a hardcoded-company smell (XPP-BP-004), not a dynamic bypass, so it is
# left to that rule.
_XCOMPANY_SELECT_RE = re.compile(r"\bcrossCompany\b", re.IGNORECASE)
_XCOMPANY_CHANGE_RE = re.compile(r"\bchangeCompany\s*\(", re.IGNORECASE)
_XCOMPANY_LITERAL_RE = re.compile(r"\s*(\"(?:[^\"\\]|\\.)*\"|'(?:[^'\\]|\\.)*')\s*")


def _expr_has_source(code: str, expr: str, before: int) -> bool:
    """True when ``expr`` is a user-input getter, or is a bare variable whose nearest preceding assignment is."""
    if any(s in expr.lower() for s in _XPP_SOURCES):
        return True
    bare = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*", expr)
    if bare:
        pat = rf"\b{re.escape(bare.group(1))}\s*\+?=\s*([^;]*);"
        assigns = [(a.start(), a.group(1)) for a in re.finditer(pat, code) if a.start() < before]
        if assigns:
            return any(s in max(assigns, key=lambda t: t[0])[1].lower() for s in _XPP_SOURCES)
    return False


def find_xpp_xcompany(text: str) -> list[dict[str, Any]]:
    """Cross-company (legal-entity isolation) candidates in one source block: an unrestricted ``crossCompany``
    select (pattern), and a ``changeCompany(x)`` whose target derives from user input (data-flow). Comment-aware,
    element-scoped text analysis; each hit is a static-risk *candidate*, not proof of a real cross-entity leak.
    Enriched shape matching the other finders (detection=True so the benchmark scores it)."""
    code = _blank_xpp_comments(text)
    out: list[dict[str, Any]] = []

    def _add(pos: int, sink: str, tainted: bool) -> None:
        out.append({"line": code.count("\n", 0, pos) + 1, "tainted": tainted, "sink": sink,
                    "category": "cross_company", "cwe": "CWE-284", "rule_id": "XPP-SEC-XCOMPANY",
                    "basis": "data_flow" if tainted else "pattern", "detection": True})

    for m in _XCOMPANY_SELECT_RE.finditer(code):
        semi = code.find(";", m.end())
        stmt = code[m.end():semi if semi != -1 else len(code)]
        if not (re.match(r"\s*:", stmt) or "dataareaid" in stmt.lower()):
            _add(m.start(), "crossCompany", False)
    for m in _XCOMPANY_CHANGE_RE.finditer(code):
        arg = _xpp_arg(code, m.end() - 1)
        if _XCOMPANY_LITERAL_RE.fullmatch(arg):
            continue  # hardcoded company -> XPP-BP-004, not a dynamic isolation bypass
        if _expr_has_source(code, arg, m.start()):
            _add(m.start(), "changeCompany", True)
    return out


# Query range injection (CWE-89): the typed X++ query API (`Query`/`QueryBuildRange`/`QueryFilter`) is the
# recommended *safe* alternative to dynamic SQL, but it is only safe when the range value is escaped. A user
# value placed straight into `queryBuildRange.value(...)` (or a `.value()` on an `addRange`/`findOrCreateRange`/
# `addQueryFilter` result) lets the attacker inject range operators, wildcards and `((...))` expression syntax
# that widen or rewrite the filter. The escaping helpers `queryValue()` / `SysQuery::value()` are the sanitizers;
# `SysQuery::valueUnlimited()` deliberately does *not* escape, so it is not treated as one.
_QRANGE_VALUE_RE = re.compile(r"\.value\s*\(")
_QRANGE_FLUENT = ("addrange", "findorcreaterange", "addqueryfilter", "addrangeext")
_QRANGE_SANITIZER_RE = re.compile(r"(?<!\.)\bqueryValue\s*\(|\bSysQuery::value\s*\(", re.IGNORECASE)


def _open_paren(text: str, close_idx: int) -> int:
    """Index of the ``(`` matching the ``)`` at ``close_idx`` (-1 if unbalanced)."""
    depth = 0
    for i in range(close_idx, -1, -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _resolve_expr(code: str, expr: str, before: int) -> str:
    """If ``expr`` is a bare variable, its nearest preceding assignment's right-hand side; else ``expr`` itself."""
    bare = re.fullmatch(r"\s*([A-Za-z_]\w*)\s*", expr)
    if bare:
        pat = rf"\b{re.escape(bare.group(1))}\s*\+?=\s*([^;]*);"
        assigns = [(a.start(), a.group(1)) for a in re.finditer(pat, code) if a.start() < before]
        if assigns:
            return max(assigns, key=lambda t: t[0])[1]
    return expr


def _qrange_tainted(code: str, expr: str, before: int, hops: int = 6,
                    seen: frozenset[str] | None = None) -> bool:
    """True if ``expr`` reaches a taint source through its assignment chain without being neutralised. Mirrors the
    reflection resolver (transitive, with a visited guard and a hop cap) but adds the query-range escaping helpers
    (``queryValue()`` / ``SysQuery::value()``) as a short-circuit: a neutraliser wrapping the expression at any hop
    marks it safe, conservatively, the same coarse rule the single-hop check used. Input laundered across several
    locals (``a = _args.parm(); b = a; range.value(b)``) is still caught."""
    if _QRANGE_SANITIZER_RE.search(expr):
        return False
    if any(s in expr.lower() for s in _XPP_SOURCES):
        return True
    if hops <= 0:
        return False
    seen = seen or frozenset()
    for ident in set(re.findall(r"[A-Za-z_]\w*", expr)):
        if ident in seen:
            continue
        resolved = _resolve_expr(code, ident, before)
        if resolved != ident and _qrange_tainted(code, resolved, before, hops - 1, seen | {ident}):
            return True
    return False


def find_xpp_qrange(text: str) -> list[dict[str, Any]]:
    """Query range injection candidates in one source block: user input reaching a Query range ``.value(...)``
    (on an ``addRange`` / ``findOrCreateRange`` / ``addQueryFilter`` result, or a declared ``QueryBuildRange``
    variable) without being wrapped in the escaping helpers ``queryValue()`` / ``SysQuery::value()``. Comment/
    string-aware, element-scoped text analysis; a hit is a data-flow *candidate*, not proof of exploitability."""
    code = _blank_xpp_comments(text)
    range_vars = {m.group(1).lower() for m in re.finditer(r"\bQueryBuildRange\s+(\w+)", code)}
    range_vars |= {m.group(1).lower() for m in
                   re.finditer(r"\b(\w+)\s*=\s*[^;]*\b(?:addRange|findOrCreateRange|addQueryFilter)\w*\s*\(", code)}
    out: list[dict[str, Any]] = []
    for m in _QRANGE_VALUE_RE.finditer(code):
        k = m.start() - 1
        while k >= 0 and code[k].isspace():
            k -= 1
        if k < 0:
            continue
        is_range = False
        if code[k] == ")":
            op = _open_paren(code, k)
            name = re.search(r"(\w+)\s*$", code[:op]) if op != -1 else None
            is_range = bool(name and name.group(1).lower() in _QRANGE_FLUENT)
        elif code[k].isalnum() or code[k] == "_":
            name = re.search(r"(\w+)\s*$", code[:k + 1])
            is_range = bool(name and name.group(1).lower() in range_vars)
        if not is_range:
            continue
        arg = _first_arg(_xpp_arg(code, m.end() - 1))
        if _qrange_tainted(code, arg, m.start()):
            out.append({"line": code.count("\n", 0, m.start()) + 1, "tainted": True, "sink": "QueryBuildRange.value",
                        "category": "query_injection", "cwe": "CWE-89", "rule_id": "XPP-SEC-QRANGE",
                        "basis": "data_flow", "detection": True})
    return out


# Direct SQL via the kernel Connection / UserConnection classes talks to the AX database straight through ADO,
# bypassing the AOS data-security layer: table and field permissions, record-level / extensible data security
# (XDS/RLS) and company (DataAreaId) partitioning are all skipped. Even a static query is a candidate, because
# the *bypass* -- not injection -- is the concern, so this is a pattern detector (always flagged, never taint).
# OdbcConnection targets an *external* database, where the AOS security model does not apply, so it is not
# flagged here; the leading word-boundary and exact class alternation keep `new OdbcConnection(` from matching.
_DIRECTSQL_RE = re.compile(r"\bnew\s+(Connection|UserConnection)\s*\(", re.IGNORECASE)
# Cross-line deepening: a kernel connection does not always arrive via `new` in the element under review -- it is
# often a method parameter, a class field or handed back by a helper. In that case `new Connection()` is absent
# and only the `<conn>.createStatement()` call reveals the direct-ADO bypass. These track a connection reference
# by its *declared type* (parameter or field/local declaration) within its brace scope, so a createStatement on a
# kernel-typed connection that was never built with `new` here is still flagged, while OdbcConnection (external)
# stays excluded. A connection built with `new ...Connection()` in scope is already flagged at the instantiation
# line, so its createStatement is suppressed to avoid double-counting the same connection.
_DIRECTSQL_KERNEL_DECL_RE = re.compile(r"\b(?:Connection|UserConnection)\s+(\w+)", re.IGNORECASE)
_DIRECTSQL_EXTERNAL_DECL_RE = re.compile(r"\bOdbcConnection\s+(\w+)", re.IGNORECASE)
_DIRECTSQL_NEW_ASSIGN_RE = re.compile(r"(\w+)\s*=\s*new\s+(?:Connection|UserConnection)\s*\(", re.IGNORECASE)
_DIRECTSQL_CREATESTMT_RE = re.compile(r"\b(\w+)\s*\.\s*createStatement\s*\(", re.IGNORECASE)


def find_xpp_directsql(text: str) -> list[dict[str, Any]]:
    """Direct-SQL candidates in one source block. Two forms, both *pattern* candidates to review (direct SQL is
    occasionally legitimate), not proof of a leak:

    * **Instantiation** of the kernel ``Connection`` / ``UserConnection`` classes (``new Connection()`` /
      ``new UserConnection()``), which open a direct ADO connection to the AX database and so bypass the AOS
      data-security layer (table/field permissions, record-level/XDS security, company partitioning).
    * **Cross-line**: ``<conn>.createStatement()`` on a connection whose *declared type* is ``Connection`` /
      ``UserConnection`` (a method parameter, a field or a local declared without ``new`` here) -- the case the
      instantiation check misses when the connection is handed in rather than built in view. A connection built
      with ``new ...Connection()`` in scope is already flagged at that line, so its ``createStatement`` is
      suppressed (no double count); ``OdbcConnection`` targets an external DB and is excluded.

    Comment- and string-aware; connection references are tracked only within their brace scope."""
    code = _blank_xpp_strings(_blank_xpp_comments(text))
    out: list[dict[str, Any]] = []
    kernel: dict[str, int] = {}        # var -> declaring depth (type Connection/UserConnection)
    external: dict[str, int] = {}      # var -> depth (OdbcConnection, external DB -- suppresses)
    new_in_scope: dict[str, int] = {}  # var -> depth (built with `new ...Connection()` here, already flagged)
    depth = 0
    for idx, line in enumerate(code.split("\n"), start=1):
        for m in _DIRECTSQL_RE.finditer(line):
            out.append({"line": idx, "tainted": False, "sink": m.group(1),
                        "category": "direct_sql", "cwe": "CWE-285", "rule_id": "XPP-SEC-DIRECTSQL",
                        "basis": "pattern", "detection": True})
        for me in _DIRECTSQL_EXTERNAL_DECL_RE.finditer(line):
            external[me.group(1)] = depth
            kernel.pop(me.group(1), None)
        for md in _DIRECTSQL_KERNEL_DECL_RE.finditer(line):
            if md.group(1) not in external:
                kernel.setdefault(md.group(1), depth)
        ma = _DIRECTSQL_NEW_ASSIGN_RE.search(line)
        if ma:
            kernel.setdefault(ma.group(1), depth)
            new_in_scope[ma.group(1)] = depth
        for mc in _DIRECTSQL_CREATESTMT_RE.finditer(line):
            v = mc.group(1)
            if v in kernel and v not in external and v not in new_in_scope:
                out.append({"line": idx, "tainted": False, "sink": "createStatement",
                            "category": "direct_sql", "cwe": "CWE-285", "rule_id": "XPP-SEC-DIRECTSQL",
                            "basis": "pattern", "detection": True})
        depth += line.count("{") - line.count("}")
        if depth < 0:
            depth = 0
        for binding in (kernel, external, new_in_scope):
            for v in [v for v, d in binding.items() if d > depth]:
                del binding[v]
    return out


# Reflection: SysDictClass / DictClass instantiate a class chosen by id and makeObject() runs its logic. When the
# class id is derived from user input (directly, or via className2Id / classIdGet wrapping input, or a variable
# assigned from input), the caller chooses which class is instantiated -- unsafe reflection (CWE-470). A literal
# classNum() or a class id taken from an existing record's type (classIdGet(record)) is not input-chosen and is
# left unflagged, so this is a pure data-flow detector (no pattern variant) to keep precision high.
_REFLECT_RE = re.compile(r"\bnew\s+(SysDictClass|DictClass)\s*\(", re.IGNORECASE)


def _xpp_expr_tainted(code: str, expr: str, before: int, hops: int = 6, seen: frozenset[str] | None = None) -> bool:
    """Whether ``expr`` carries user input, following bare-variable assignments transitively (not just one hop).
    ``_resolve_expr`` rewrites a single bare variable to its nearest preceding assignment; this walks the chain,
    so input laundered through an intermediate local or a wrapper call -- ``name = _args.parm(); id =
    className2Id(name); new SysDictClass(id)`` -- is still seen. Every identifier in ``expr`` is resolved and
    recursed into, with a visited set (cycle guard) and a hop cap to bound the walk; a literal or a value from a
    record's type resolves to no source and stays untainted."""
    if any(s in expr.lower() for s in _XPP_SOURCES):
        return True
    if hops <= 0:
        return False
    seen = seen or frozenset()
    for ident in set(re.findall(r"[A-Za-z_]\w*", expr)):
        if ident in seen:
            continue
        resolved = _resolve_expr(code, ident, before)
        if resolved != ident and _xpp_expr_tainted(code, resolved, before, hops - 1, seen | {ident}):
            return True
    return False


def find_xpp_reflection(text: str) -> list[dict[str, Any]]:
    """Unsafe-reflection candidates in one source block: a ``SysDictClass`` / ``DictClass`` instantiated with a
    class id derived from user input, so ``makeObject()`` can construct an attacker-chosen class. The class-id
    argument is traced through intermediate locals and wrapper calls (``className2Id`` / ``classIdGet``)
    transitively, so input laundered across several assignments is still caught. Comment-aware, element-scoped
    text analysis; a hit is a data-flow *candidate*, not proof the class is attacker-controlled."""
    code = _blank_xpp_comments(text)
    out: list[dict[str, Any]] = []
    for m in _REFLECT_RE.finditer(code):
        arg = _first_arg(_xpp_arg(code, m.end() - 1))
        if _xpp_expr_tainted(code, arg, m.start()):
            out.append({"line": code.count("\n", 0, m.start()) + 1, "tainted": True, "sink": m.group(1),
                        "category": "unsafe_reflection", "cwe": "CWE-470", "rule_id": "XPP-SEC-REFLECT",
                        "basis": "data_flow", "detection": True})
    return out


# Insecure deserialization: these .NET formatters record and reconstruct the concrete type of every object in
# the payload, so deserializing attacker-influenced data with them allows object injection / code execution via
# gadget chains (CWE-502). They are flagged whenever a .Deserialize() / .ReadObject() call is made on one -- the
# unsafe formatter *type*, not input provenance, is the risk, so this is a pattern detector (like XXE). A
# type-bound deserializer (DataContractSerializer / XmlSerializer bound to a fixed type) is not flagged.
_DESER_UNSAFE = ("binaryformatter", "netdatacontractserializer", "soapformatter", "losformatter",
                 "objectstateformatter")
_DESER_CALL_RE = re.compile(r"\.(?:Deserialize|ReadObject)\s*\(", re.IGNORECASE)


def _deser_unsafe_name(name: str) -> bool:
    """True when a (possibly namespace-qualified) type name ends in one of the unsafe formatter classes."""
    low = name.lower()
    return any(low == f or low.endswith("." + f) for f in _DESER_UNSAFE)


def _deser_receiver_type(code: str, var: str, before: int) -> str:
    """Type of the nearest declaration/assignment of ``var`` *before* ``before`` (so a later same-named variable in
    another method/block does not leak across), or '' if none. Keeps the receiver check element-local."""
    v = re.escape(var)
    best_pos, best_type = -1, ""
    for mm in re.finditer(rf"\b([\w.]+)\s+{v}\s*[;=]", code):          # <type> var ;  /  <type> var =
        if mm.start() < before and mm.start() > best_pos:
            best_pos, best_type = mm.start(), mm.group(1)
    for mm in re.finditer(rf"\b{v}\s*=\s*new\s+([\w.]+)\s*\(", code):  # var = new <type>(
        if mm.start() < before and mm.start() > best_pos:
            best_pos, best_type = mm.start(), mm.group(1)
    return best_type


def find_xpp_deserialization(text: str) -> list[dict[str, Any]]:
    """Insecure-deserialization candidates in one source block: a ``.Deserialize()`` / ``.ReadObject()`` call on an
    unsafe .NET formatter (``BinaryFormatter`` / ``NetDataContractSerializer`` / ``SoapFormatter`` / ``LosFormatter``
    / ``ObjectStateFormatter``), whether called inline on ``new <formatter>(...)`` or through a variable whose
    nearest preceding declaration is one. Comment-aware, element-scoped text analysis; a hit is a static-risk
    *candidate* (the formatter is unsafe by design), not proof the data is attacker-controlled."""
    code = _blank_xpp_comments(text)
    out: list[dict[str, Any]] = []
    for m in _DESER_CALL_RE.finditer(code):
        k = m.start() - 1
        while k >= 0 and code[k].isspace():
            k -= 1
        if k < 0:
            continue
        sink = None
        if code[k] == ")":  # inline: new <formatter>(...).Deserialize(...)
            op = _open_paren(code, k)
            name = re.search(r"([\w.]+)\s*$", code[:op]) if op != -1 else None
            if name and _deser_unsafe_name(name.group(1)):
                sink = name.group(1).rsplit(".", 1)[-1]
        elif code[k].isalnum() or code[k] == "_":  # variable: resolve to its nearest preceding declared type
            name = re.search(r"(\w+)\s*$", code[:k + 1])
            if name and _deser_unsafe_name(_deser_receiver_type(code, name.group(1), m.start())):
                sink = _deser_receiver_type(code, name.group(1), m.start()).rsplit(".", 1)[-1]
        if sink:
            out.append({"line": code.count("\n", 0, m.start()) + 1, "tainted": False, "sink": sink,
                        "category": "deserialization", "cwe": "CWE-502", "rule_id": "XPP-SEC-DESER",
                        "basis": "pattern", "detection": True})
    return out


# Weak cryptography: X++ reaches the .NET crypto classes; naming a broken hash (MD5 / SHA-1 / RIPEMD), a weak
# cipher (DES / 3DES / RC2 / RC4) or ECB mode is a risk fixed by the *algorithm*, not by data flow, so this is a
# pattern detector. Strong algorithms (SHA-256+/SHA-3, AES) and modes (CBC/GCM/CTR) are not flagged. The .NET
# surface X++ uses: a `new <provider>()`, a `<algo>::Create()` factory, a `CreateFromName("<algo>")` string, or
# `CipherMode::ECB`. Comments are stripped first; string literals are kept so the `CreateFromName` name matches.
_WEAKCRYPTO_RULES: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bnew\s+(?:[\w.]+\.)?(MD5|SHA1|RIPEMD160)(?:CryptoServiceProvider|Managed)\b", re.I), "CWE-328"),
    (re.compile(r"\b(MD5|SHA1|RIPEMD160)\s*(?:::|\.)\s*Create\s*\(", re.I), "CWE-328"),
    (re.compile(r"\b(?:CreateFromName|Create)\s*\(\s*\"(MD5|MD4|MD2|SHA-?1|SHA0|RIPEMD160)\"", re.I), "CWE-328"),
    (re.compile(r"\bnew\s+(?:[\w.]+\.)?(DES|TripleDES|RC2)CryptoServiceProvider\b", re.I), "CWE-327"),
    (re.compile(r"\b(TripleDES|DES|RC2)\s*(?:::|\.)\s*Create\s*\(", re.I), "CWE-327"),
    (re.compile(r"\bCipherMode\s*(?:::|\.)\s*(ECB)\b", re.I), "CWE-327"),
    (re.compile(r"\b(?:CreateFromName|Create)\s*\(\s*\"(DES|TripleDES|3DES|DESede|RC2|RC4|ARCFOUR)\"", re.I), "CWE-327"),
]


# Cross-line: the algorithm name handed to a factory as a bare *variable* rather than a literal
# (`str algo = "MD5"; CryptoConfig::CreateFromName(algo);`). Resolving the variable to its nearest assignment and
# matching the normalised name against the known-weak set catches it; the name set is the guard, so a factory call
# whose variable resolves to a strong name (SHA-256, AES) or anything else is not flagged.
_WEAKCRYPTO_CREATE_VAR_RE = re.compile(r"\b(?:CreateFromName|Create)\s*\(\s*([A-Za-z_]\w*)\s*\)", re.IGNORECASE)
_WEAKCRYPTO_LITERAL_RE = re.compile(r'^\s*"([^"]*)"\s*$')
_WEAKCRYPTO_NAME_CWE: dict[str, str] = {
    "MD5": "CWE-328", "MD4": "CWE-328", "MD2": "CWE-328", "SHA1": "CWE-328", "SHA0": "CWE-328",
    "RIPEMD160": "CWE-328", "RIPEMD": "CWE-328",
    "DES": "CWE-327", "TRIPLEDES": "CWE-327", "3DES": "CWE-327", "DESEDE": "CWE-327",
    "RC2": "CWE-327", "RC4": "CWE-327", "ARCFOUR": "CWE-327",
}


def find_xpp_weakcrypto(text: str) -> list[dict[str, Any]]:
    """Weak-cryptography candidates in one source block: a broken hash (MD5 / SHA-1 / RIPEMD), a weak cipher
    (DES / 3DES / RC2 / RC4) or ECB mode, named through the .NET crypto classes X++ calls -- the name given as a
    literal, or, across lines, through a local whose nearest assignment is a weak-algorithm name string
    (``str algo = "MD5"; ...CreateFromName(algo)``). A pattern candidate -- the algorithm is the risk, independent
    of data flow; strong algorithms (SHA-256+/SHA-3, AES) and modes (CBC/GCM/CTR) are not flagged. At most one hit
    per line."""
    code = _blank_xpp_comments(text)
    seen: set[int] = set()
    out: list[dict[str, Any]] = []

    def add(line: int, sink: str, cwe: str) -> None:
        if line not in seen:
            seen.add(line)
            out.append({"line": line, "tainted": False, "sink": sink, "category": "insecure_crypto",
                        "cwe": cwe, "rule_id": "XPP-SEC-WEAKCRYPTO", "basis": "pattern", "detection": True})

    for patt, cwe in _WEAKCRYPTO_RULES:
        for m in patt.finditer(code):
            sink = m.group(1)
            add(code.count("\n", 0, m.start()) + 1, "ECB mode" if sink.upper() == "ECB" else sink.upper(), cwe)
    for m in _WEAKCRYPTO_CREATE_VAR_RE.finditer(code):
        resolved = _resolve_expr(code, m.group(1), m.start())
        if resolved == m.group(1):
            continue
        lm = _WEAKCRYPTO_LITERAL_RE.match(resolved.strip())
        if not lm:
            continue
        name = lm.group(1).strip().upper().replace("-", "")
        cwe = _WEAKCRYPTO_NAME_CWE.get(name)
        if cwe:
            add(code.count("\n", 0, m.start()) + 1, name, cwe)
    return sorted(out, key=lambda h: h["line"])


# Hard-coded credentials: a password baked into source as a string literal and passed to a .NET credential sink
# X++ reaches -- a `set_Password("...")` property setter or `new NetworkCredential(user, "...")`. The generic
# secrets scanner (cia.security.secrets) already flags connection strings and `password = "..."` assignments, even
# on X++, so this detector deliberately covers only the .NET-interop sinks that scanner misses. Comments are
# stripped but string literals are kept. Only a non-empty, non-template literal is a candidate; a variable, a
# credential-store lookup, an empty string or a `<placeholder>` / `${...}` template is not flagged.
_HARDCRED_SETPWD_RE = re.compile(r"\.set_Password\s*\(\s*\"([^\"]*)\"", re.IGNORECASE)
_HARDCRED_NETCRED_RE = re.compile(r"\bnew\s+(?:[\w.]+\.)?NetworkCredential\s*\(\s*[^,)]*,\s*\"([^\"]*)\"", re.IGNORECASE)
# Cross-line: the same two sinks but with a bare *variable* password argument (no literal in the call). The
# generic secrets scanner only catches the literal at its assignment when the variable is secret-named
# (`pwd = "..."`); an innocuously-named local (`str v = "..."; cred.set_Password(v);`) slips past both it and the
# literal-only patterns above. Resolving the variable to its nearest assignment and re-checking the literal
# catches that; a bare variable has no comma or quote, so these capture it without any string-aware arg splitting.
_HARDCRED_SETPWD_VAR_RE = re.compile(r"\.set_Password\s*\(\s*([A-Za-z_]\w*)\s*\)", re.IGNORECASE)
_HARDCRED_NETCRED_VAR_RE = re.compile(
    r"\bnew\s+(?:[\w.]+\.)?NetworkCredential\s*\(\s*(?:\"[^\"]*\"|[^,()\"]*)\s*,\s*([A-Za-z_]\w*)\s*[,)]",
    re.IGNORECASE)
_HARDCRED_LITERAL_RE = re.compile(r'^\s*"([^"]*)"\s*$')


def _hardcred_is_literal_secret(val: str) -> bool:
    """A captured string literal is a hard-coded credential candidate when it is non-empty and not a template
    placeholder (``<password>``, ``${pwd}``, ``%PWD%``, ...)."""
    v = val.strip()
    return bool(v) and not any(c in v for c in "<>{}$%")


def find_xpp_hardcred(text: str) -> list[dict[str, Any]]:
    """Hard-coded-credential candidates in one source block: a password passed to a .NET credential sink --
    ``set_Password(...)`` or ``new NetworkCredential(user, ...)`` -- either as a string literal in the call or,
    across lines, as a local variable whose nearest preceding assignment is a literal (``str v = "...";
    cred.set_Password(v);``). A pattern candidate (the hard-coded literal is the risk). Connection strings and
    secret-named ``password = "..."`` assignments are handled by the generic secrets scanner, not here; the
    cross-line form adds the sink-side signal that scanner misses when the variable is not secret-named. A
    variable resolving to a non-literal (a credential-store lookup, another variable) or to a template
    placeholder is not flagged. At most one hit per line."""
    code = _blank_xpp_comments(text)
    seen: set[int] = set()
    out: list[dict[str, Any]] = []

    def add(line: int, sink: str) -> None:
        if line not in seen:
            seen.add(line)
            out.append({"line": line, "tainted": False, "sink": sink, "category": "hardcoded_secret",
                        "cwe": "CWE-798", "rule_id": "XPP-SEC-HARDCRED", "basis": "pattern", "detection": True})

    for patt, sink in ((_HARDCRED_SETPWD_RE, "set_Password"), (_HARDCRED_NETCRED_RE, "NetworkCredential")):
        for m in patt.finditer(code):
            if _hardcred_is_literal_secret(m.group(1)):
                add(code.count("\n", 0, m.start()) + 1, sink)
    for patt, sink in ((_HARDCRED_SETPWD_VAR_RE, "set_Password"), (_HARDCRED_NETCRED_VAR_RE, "NetworkCredential")):
        for m in patt.finditer(code):
            lit = _HARDCRED_LITERAL_RE.match(_resolve_expr(code, m.group(1), m.start()).strip())
            if lit and _hardcred_is_literal_secret(lit.group(1)):
                add(code.count("\n", 0, m.start()) + 1, sink)
    return sorted(out, key=lambda h: h["line"])


# Insecure randomness: a security-sensitive value built from a non-cryptographic PRNG. X++ reaches two such
# generators -- the .NET `System.Random` and the native X++ `RandomGenerate` class -- both predictable, clock-seeded
# LCGs. Like the generic CIA-SEC-CRYPTO-WEAK-RANDOM rule (scoped to CODE, which does not include X++, so it never
# runs here), this is a *pattern* detector that fires only when a weak-PRNG sink shares a statement with a
# security-value keyword (token / secret / password / nonce / salt / otp / session / ...), keeping it off the many
# benign uses (sampling, jitter, test data). A CSPRNG named on the line (RandomNumberGenerator /
# RNGCryptoServiceProvider / SecureRandom) suppresses the line. Comments and string literals are blanked first.
_WEAKRAND_SINK_RE = re.compile(
    r"(?P<net>\bnew\s+(?:System\s*\.\s*)?Random\s*\()"
    r"|(?P<rg>\bRandomGenerate\b|\.\s*random(?:Int|Real|PositiveInt)\s*\()", re.IGNORECASE)
_WEAKRAND_KEY_RE = re.compile(
    r"token|secret|password|passwd|pwd|nonce|salt|otp|session|csrf|apikey|api_key|authcode|authtoken|"
    r"resetcode|verificationcode|verifycode|privatekey|cryptokey|onetimecode", re.IGNORECASE)
_WEAKRAND_CSPRNG_RE = re.compile(r"RNGCryptoServiceProvider|RandomNumberGenerator|SecureRandom", re.IGNORECASE)


def find_xpp_weakrand(text: str) -> list[dict[str, Any]]:
    """Insecure-randomness candidates in one source block: a non-cryptographic PRNG (.NET ``System.Random`` or the
    X++ ``RandomGenerate`` class) used on the same statement as a security-value keyword (token / password / salt /
    nonce / otp / session / ...). A pattern candidate at the family's usual confidence -- the generator is
    predictable; a line that also names a CSPRNG (``RandomNumberGenerator`` / ``RNGCryptoServiceProvider`` /
    ``SecureRandom``) is not flagged. At most one hit per line; benign (non-security) randomness is not flagged."""
    code = _blank_xpp_strings(_blank_xpp_comments(text))
    out: list[dict[str, Any]] = []
    for idx, line in enumerate(code.split("\n"), start=1):
        if _WEAKRAND_CSPRNG_RE.search(line):
            continue
        m = _WEAKRAND_SINK_RE.search(line)
        if not m or not _WEAKRAND_KEY_RE.search(line[:m.start()]):
            continue
        sink = "System.Random" if m.group("net") else "RandomGenerate"
        out.append({"line": idx, "tainted": False, "sink": sink, "category": "insecure_crypto",
                    "cwe": "CWE-338", "rule_id": "XPP-SEC-WEAKRAND", "basis": "pattern", "detection": True})
    return out


# Hard-coded cryptographic key / IV / salt: key material baked into source as a literal and handed to a .NET crypto
# primitive X++ reaches -- a symmetric-cipher key/IV setter (`set_Key(...)` / `set_IV(...)`) or a key-derivation
# constructor (`Rfc2898DeriveBytes` / `PasswordDeriveBytes`). This is distinct from XPP-SEC-HARDCRED (a password to
# a credential sink, CWE-798) and XPP-SEC-WEAKCRYPTO (the choice of a broken algorithm, CWE-327): here the algorithm
# may be strong yet the key is a constant, so the ciphertext is reversible by anyone with the source. The generic
# CWE-321 rule is a committed-*file* classifier (a file named like a private key), never X++ code, so this is
# additive. Comments are stripped but string literals are kept; the literal must be a real, non-placeholder value.
_CRYPTOKEY_SINK_RE = re.compile(
    r"\.\s*set_(Key|IV)\s*\(|\bnew\s+(?:[\w.]+\.)?(Rfc2898DeriveBytes|PasswordDeriveBytes)\b", re.IGNORECASE)
_CRYPTOKEY_LITERAL_RE = re.compile(
    r"\bGetBytes\s*\(\s*\"([^\"]*)\""                                          # Encoding...GetBytes("literal")
    r"|\bnew\s+(?:[\w.]+\.)?(?:Rfc2898DeriveBytes|PasswordDeriveBytes)\s*\(\s*\"([^\"]*)\"",  # KDF("literal", ...)
    re.IGNORECASE)
_CRYPTOKEY_CSPRNG_RE = re.compile(r"RNGCryptoServiceProvider|RandomNumberGenerator|KeyVault|getSecret|fromConfig",
                                  re.IGNORECASE)
# Cross-line: a cipher key/IV setter handed a bare *variable* whose nearest assignment builds the key material from
# a literal (`var key = Encoding::get_UTF8().GetBytes("...");` … `aes.set_Key(key);`). The literal is on the
# assignment line, the sink on another, so the same-line scan above (and the generic secrets scanner, which only
# classifies a literal as a crypto key when the `set_` sink is on the same line) both miss it.
_CRYPTOKEY_SETTER_VAR_RE = re.compile(r"\.\s*set_(Key|IV)\s*\(\s*([A-Za-z_]\w*)\s*\)", re.IGNORECASE)


def find_xpp_cryptokey(text: str) -> list[dict[str, Any]]:
    """Hard-coded-cryptographic-key candidates in one source block: a literal key / IV / salt (via ``GetBytes("...")``
    or a literal key-derivation constructor argument) handed to a .NET cipher key/IV setter or a
    ``Rfc2898DeriveBytes`` / ``PasswordDeriveBytes`` KDF -- directly on the sink line, or, across lines, through a
    local whose nearest assignment builds the key material from such a literal (``var key = ...GetBytes("...");``
    ``aes.set_Key(key);``). A pattern candidate -- the constant key is the risk, independent of data flow. A key
    read from a vault / config / secure RNG, or a variable resolving to one, is not flagged, nor is a placeholder
    (``<key>`` / ``${...}``) or empty literal. At most one hit per line."""
    code = _blank_xpp_comments(text)
    seen: set[int] = set()
    out: list[dict[str, Any]] = []

    def add(line: int, sink: str) -> None:
        if line not in seen:
            seen.add(line)
            out.append({"line": line, "tainted": False, "sink": sink, "category": "hardcoded_crypto_key",
                        "cwe": "CWE-321", "rule_id": "XPP-SEC-CRYPTOKEY", "basis": "pattern", "detection": True})

    for idx, line in enumerate(code.split("\n"), start=1):
        m = _CRYPTOKEY_SINK_RE.search(line)
        if not m or _CRYPTOKEY_CSPRNG_RE.search(line):
            continue
        lit = _CRYPTOKEY_LITERAL_RE.search(line)
        if not lit or not _hardcred_is_literal_secret(next(g for g in lit.groups() if g is not None)):
            continue
        add(idx, f"set_{m.group(1)}" if m.group(1) else m.group(2))
    for m in _CRYPTOKEY_SETTER_VAR_RE.finditer(code):
        resolved = _resolve_expr(code, m.group(2), m.start())
        if resolved == m.group(2) or _CRYPTOKEY_CSPRNG_RE.search(resolved):
            continue
        lit = _CRYPTOKEY_LITERAL_RE.search(resolved)
        if lit and _hardcred_is_literal_secret(next(g for g in lit.groups() if g is not None)):
            add(code.count("\n", 0, m.start()) + 1, f"set_{m.group(1)}")
    return sorted(out, key=lambda h: h["line"])


# Sensitive data written to a log: a secret-looking identifier (password / token / secret / connection string /
# API key / private key / ...) passed to an X++ log sink (info / warning / error / checkFailed, infolog.add or
# Debug::printDebug). Distinct from XPP-SEC-LOGINJECT (CWE-117, attacker *input* forging log lines): here the risk
# is a *secret* landing in a persisted, widely readable log (CWE-532). The generic CWE-532 rule is a committed-file
# classifier (shell-history files), never X++ code, so this is additive. Comments and string literals are blanked
# first, so the keyword must be a real identifier (a secret value), not a word inside a logged message.
_LOGLEAK_SINK_RE = re.compile(
    r"\b(?:info|warning|error|checkFailed)\s*\(|\binfolog\s*\.\s*add\s*\(|\bDebug\s*::\s*printDebug\s*\(",
    re.IGNORECASE)
_LOGLEAK_KEY_RE = re.compile(
    r"password|passwd|pwd|secret|token|apikey|api_key|privatekey|private_key|connectionstring|connstring|"
    r"credential|authtoken|accesskey|clientsecret|sessionkey|cryptokey", re.IGNORECASE)


def find_xpp_logleak(text: str) -> list[dict[str, Any]]:
    """Sensitive-data-in-log candidates in one source block: an X++ log sink (info / warning / error / checkFailed,
    infolog.add or Debug::printDebug) whose arguments reference a secret-looking identifier (password / token /
    secret / connection string / API key / ...). A pattern candidate -- a secret in a persisted log is readable far
    beyond its intended audience. Comments and string literals are blanked first, so a secret *value* (an
    identifier) is required, not merely the word appearing in a static message. At most one hit per line."""
    code = _blank_xpp_strings(_blank_xpp_comments(text))
    out: list[dict[str, Any]] = []
    for idx, line in enumerate(code.split("\n"), start=1):
        m = _LOGLEAK_SINK_RE.search(line)
        if not m or not _LOGLEAK_KEY_RE.search(line[m.end():]):
            continue
        out.append({"line": idx, "tainted": False, "sink": m.group(0).split("(")[0].strip().rstrip(".:").strip(),
                    "category": "sensitive_log", "cwe": "CWE-532", "rule_id": "XPP-SEC-LOGLEAK",
                    "basis": "pattern", "detection": True})
    return out


# Dangerous permission assertion (execution with unnecessary privilege): a Code Access Security `.assert()` on a
# .NET/X++ permission object elevates the code that follows beyond the *caller's* granted rights (unlike `.demand()`,
# which only checks). The common X++ shape is `new SqlStatementExecutePermission(...).assert()` /
# `new InteropPermission(InteropKind::ClrInterop).assert()`. A pattern candidate -- the elevation is the risk and
# must be reviewed; `revertAssert()` / `.demand()` are the safe counterparts. Distinct from XPP-SEC-DIRECTSQL
# (a direct Connection) and the XPP-BP-002 skipAOSValidation best-practice rule. Comments/strings blanked first.
_PRIVASSERT_PERM_NAMES = (
    r"SqlStatementExecutePermission|InteropPermission|FileIOPermission|RunAsPermission|CodeAccessPermission|"
    r"RegistryPermission|SocketPermission|WebRequestPermission|EnvironmentPermission|ReflectionPermission|"
    r"DirectoryServicesPermission")
_PRIVASSERT_PERM_RE = re.compile(_PRIVASSERT_PERM_NAMES, re.IGNORECASE)
_PRIVASSERT_ASSERT_RE = re.compile(r"\.\s*assert\s*\(", re.IGNORECASE)
# cross-line: a local assigned a freshly constructed CAS permission, then `.assert()`ed on a later line.
_PRIVASSERT_PERM_ASSIGN_RE = re.compile(
    r"(\w+)\s*=\s*new\s+(?:\w+\s*\.\s*)*(" + _PRIVASSERT_PERM_NAMES + r")\b", re.IGNORECASE)
_PRIVASSERT_ASSERT_OBJ_RE = re.compile(r"(\w+)\s*\.\s*assert\s*\(", re.IGNORECASE)


def find_xpp_privassert(text: str) -> list[dict[str, Any]]:
    """Dangerous-privilege-assertion candidates in one source block: a `.assert()` on a Code Access Security
    permission (SqlStatementExecutePermission / InteropPermission / FileIOPermission / ...), which runs the
    following code with the asserted right regardless of the caller's grants. Flagged both when the permission and
    the `.assert()` are on the same statement (`new SqlStatementExecutePermission(...).assert()`) and across lines
    (`perm = new SqlStatementExecutePermission(...);` ... `perm.assert();`) via a local tracked within its brace
    scope, so a later-reused name in another method is not matched. A pattern candidate -- the elevation is the
    risk; `revertAssert()` / `.demand()` are not flagged. At most one hit per line."""
    code = _blank_xpp_strings(_blank_xpp_comments(text))
    out: list[dict[str, Any]] = []
    bound: dict[str, tuple[int, str]] = {}  # local -> (declaring brace depth, permission class)
    depth = 0
    for idx, line in enumerate(code.split("\n"), start=1):
        ma = _PRIVASSERT_PERM_ASSIGN_RE.search(line)
        if ma:
            bound[ma.group(1)] = (depth, ma.group(2))
        if _PRIVASSERT_ASSERT_RE.search(line):
            perm: str | None = None
            m = _PRIVASSERT_PERM_RE.search(line)
            if m:
                perm = m.group(0)
            else:
                mo = _PRIVASSERT_ASSERT_OBJ_RE.search(line)
                if mo and mo.group(1) in bound:
                    perm = bound[mo.group(1)][1]
            if perm is not None:
                out.append({"line": idx, "tainted": False, "sink": perm, "category": "unnecessary_privilege",
                            "cwe": "CWE-250", "rule_id": "XPP-SEC-PRIVASSERT", "basis": "pattern", "detection": True})
        depth += line.count("{") - line.count("}")
        if bound:
            bound = {v: d for v, d in bound.items() if d[0] <= depth}
    return out


# Exception / stack-trace exposure: an exception's full internal detail (a stack trace, or the exception's
# ToString()) written to a user-facing log sink (info / warning / error / checkFailed / infolog.add) leaks server
# internals -- class names, file paths, SQL, call stacks -- to the user (CWE-209). Logging only the exception's
# *message* (`get_Message()`) or a static text is the safe counterpart and is not flagged; Debug::printDebug (a
# developer-only sink) is excluded. A pattern candidate. Comments/strings blanked first.
_EXCEXPOSE_SINK_RE = re.compile(
    r"\b(?:info|warning|error|checkFailed)\s*\(|\binfolog\s*\.\s*add\s*\(", re.IGNORECASE)
_EXCEXPOSE_DETAIL_RE = re.compile(
    r"\bget_?StackTrace\s*\(|\.\s*get_InnerException\s*\("
    r"|(?<![\w])_?(?:ex|exc|exception)\s*\.\s*ToString\s*\(", re.IGNORECASE)
# cross-line: a local assigned the exception detail, then written to a log sink on a later line.
_EXCEXPOSE_ASSIGN_RE = re.compile(r"(\w+)\s*=(?!=)\s*(.*)$")


def find_xpp_excexpose(text: str) -> list[dict[str, Any]]:
    """Exception-exposure candidates in one source block: an exception stack trace / full ToString() reaching a
    user-facing log sink (info / warning / error / checkFailed / infolog.add). Flagged both when the detail is in
    the sink's own argument (`error(ex.ToString())`) and across lines (`str d = ex.getStackTrace();` ...
    `error(d);`) via a local tracked within its brace scope, so a later-reused name in another method is not
    matched. A pattern candidate -- it leaks server internals to the user; logging only the message
    (`get_Message()`) or static text is not flagged, and the developer-only Debug::printDebug sink is excluded. At
    most one hit per line."""
    code = _blank_xpp_strings(_blank_xpp_comments(text))
    out: list[dict[str, Any]] = []
    bound: dict[str, int] = {}  # local -> declaring brace depth (holds an exception's stack trace / ToString())
    depth = 0
    for idx, line in enumerate(code.split("\n"), start=1):
        am = _EXCEXPOSE_ASSIGN_RE.search(line)
        if am and _EXCEXPOSE_DETAIL_RE.search(am.group(2)):
            bound[am.group(1)] = depth
        m = _EXCEXPOSE_SINK_RE.search(line)
        if m:
            args = line[m.end():]
            leaked = bool(_EXCEXPOSE_DETAIL_RE.search(args)) or any(
                re.search(r"\b" + re.escape(v) + r"\b", args) for v in bound)
            if leaked:
                out.append({"line": idx, "tainted": False,
                            "sink": m.group(0).split("(")[0].strip().rstrip(".:").strip(),
                            "category": "error_exposure", "cwe": "CWE-209", "rule_id": "XPP-SEC-EXCEXPOSE",
                            "basis": "pattern", "detection": True})
        depth += line.count("{") - line.count("}")
        if bound:
            bound = {v: d for v, d in bound.items() if d <= depth}
    return out


# Missing authorization on an entry point: an X++ method callable from the client (a service operation, or a
# `server`/`public` method reached through a menu item or AIF/OData) carries `[SysEntryPointAttribute(false)]`, which
# turns OFF the automatic server-side authorization (customized-permission) check that D365 would otherwise run for
# that entry point (CWE-862). `[SysEntryPointAttribute(true)]` (the default) keeps the check; a method with no
# attribute is not flagged. Comments/strings blanked first.
_ENTRYAUTH_RE = re.compile(r"SysEntryPointAttribute\s*\(\s*(?:\w+\s*=\s*)?false\s*\)", re.IGNORECASE)


def find_xpp_entryauth(text: str) -> list[dict[str, Any]]:
    """Missing-authorization candidates in one source block: a `[SysEntryPointAttribute(false)]` annotation, which
    disables the server-side authorization check on a client-callable entry point. A pattern candidate -- the
    disabled check is the risk and must be reviewed; `[SysEntryPointAttribute(true)]` / the default (no attribute)
    are not flagged. At most one hit per line."""
    code = _blank_xpp_strings(_blank_xpp_comments(text))
    out: list[dict[str, Any]] = []
    for idx, line in enumerate(code.split("\n"), start=1):
        if _ENTRYAUTH_RE.search(line):
            out.append({"line": idx, "tainted": False, "sink": "SysEntryPointAttribute",
                        "category": "missing_authorization", "cwe": "CWE-862", "rule_id": "XPP-SEC-ENTRYAUTH",
                        "basis": "pattern", "detection": True})
    return out


# Insecure temporary file (CWE-377): a temporary file created with a predictable name, or in a fixed, shared
# location. Two shapes. (1) The .NET temp-file API `System.IO.Path::GetTempFileName()`, which returns a
# predictably-named file in the common temp directory and leaves a race window between creation and use. (2) A
# hard-coded path literal into a world-writable temp directory (`C:\Temp\...`, `C:\Windows\Temp\...`, `/tmp/...`)
# -- a fixed location an attacker can predict and pre-create (symlink / TOCTOU / information disclosure). The
# hardened counterparts -- `System.IO.Path::GetRandomFileName()` for a cryptographically random name, or a
# per-user / configured directory -- are not flagged. A pattern candidate. Comments are blanked first; string
# contents are kept (the path literal lives inside a string).
_TEMPFILE_CALL_RE = re.compile(
    r"\b(?:System\s*\.\s*IO\s*\.\s*)?Path\s*::\s*GetTempFileName\s*\(", re.IGNORECASE)
_TEMPFILE_PATH_RE = re.compile(
    r'"[^"\n]*?(?:[A-Za-z]:\\(?:Windows\\)?T(?:e)?mp\\|\\Te?mp\\|/(?:var/)?tmp/)[^"\n]*"', re.IGNORECASE)


def find_xpp_tempfile(text: str) -> list[dict[str, Any]]:
    """Insecure-temporary-file candidates in one source block: a `Path::GetTempFileName()` call (a
    predictably-named temp file with a creation/use race) or a hard-coded temp-directory path literal
    (``C:\\Temp\\...``, ``/tmp/...`` -- a fixed, shared, attacker-predictable location). A pattern candidate;
    ``System.IO.Path::GetRandomFileName()`` and a per-user / configured directory are not flagged. At most one hit
    per line."""
    code = _blank_xpp_comments(text)
    out: list[dict[str, Any]] = []
    for idx, line in enumerate(code.split("\n"), start=1):
        if _TEMPFILE_CALL_RE.search(line):
            sink = "Path::GetTempFileName"
        elif _TEMPFILE_PATH_RE.search(line):
            sink = "a hard-coded temp path"
        else:
            continue
        out.append({"line": idx, "tainted": False, "sink": sink, "category": "insecure_temp_file",
                    "cwe": "CWE-377", "rule_id": "XPP-SEC-TEMPFILE", "basis": "pattern", "detection": True})
    return out


def find_xpp_security(text: str) -> list[dict[str, Any]]:
    """Every X++ security candidate in one source block: the twelve dynamic-code injection families
    (SQL / code / command / path / SSRF / LDAP / XSS / XPath / open-redirect / e-mail-header / log / format-string),
    unsafe-XML (XXE) configuration, cross-company (legal-entity isolation)
    access, query range injection, direct-SQL AOS-security bypass, unsafe reflection, insecure deserialization,
    weak cryptography, hard-coded credentials, insecure randomness (weak PRNG), hard-coded cryptographic keys,
    sensitive data in logs, dangerous privilege assertion, exception exposure, missing authorization on an
    entry point, and insecure temporary file. Each hit carries {line, tainted,
    sink, category, cwe, rule_id, basis, detection}. Used by the D365 phase to raise `XPP-SEC-*` and by the
    benchmark harness (which scores the `detection` hits) against the same shipping detectors."""
    return (find_xpp_injections(text) + find_xpp_xxe(text) + find_xpp_xcompany(text) + find_xpp_qrange(text)
            + find_xpp_directsql(text) + find_xpp_reflection(text) + find_xpp_deserialization(text)
            + find_xpp_weakcrypto(text) + find_xpp_hardcred(text) + find_xpp_weakrand(text)
            + find_xpp_cryptokey(text) + find_xpp_logleak(text) + find_xpp_privassert(text)
            + find_xpp_excexpose(text) + find_xpp_entryauth(text) + find_xpp_tempfile(text))


# ------------------------------------------------------------------------ reporting audit


def evaluate_reports(elems: list[Elem], sink: DiagSink, by_name: dict[tuple[str, str], list[Elem]]) -> list[dict[str, Any]]:
    reports = [e for e in elems if e.etype == "AxReport"]
    output_objects = {(e.info.properties.get("Object") or "").lower() for e in elems if e.etype == "AxMenuItemOutput"}
    controller_reports: dict[str, set[str]] = defaultdict(set)
    for e in elems:
        for m in e.methods():
            for (rtype, rname, _ln) in m.references:
                if rtype == "AxReport":
                    controller_reports[(m.owner or e.name).lower()].add(rname.lower())
    used: set[str] = set()
    for obj in output_objects:
        used.add(obj)
        used.update(controller_reports.get(obj, set()))
    rows = []
    sigs: dict[tuple, list[Elem]] = defaultdict(list)
    for r in reports:
        dss = r.info.details.get("datasets", [])
        dp = sorted({d.get("dp_class") for d in dss if d.get("dp_class")})
        rows.append({"report": r.name, "path": r.path, "datasets": len(dss), "dp_classes": dp,
                     "parameters": len(r.info.details.get("parameters", [])), "designs": len(r.info.details.get("designs", [])),
                     "used": r.name.lower() in used})
        if r.name.lower() not in used and r.custom:
            sink.add(r, "RPT-001", f"report {r.name}", line=r.info.name_line)
        sig = tuple(sorted((d.get("dp_class"), d.get("temp_table"), d.get("query_object")) for d in dss))
        if sig:
            sigs[sig].append(r)
    for sig, rs in sigs.items():
        if len(rs) > 1:
            for r in rs:
                sink.add(r, "RPT-004", f"report {r.name} has the same datasets as {', '.join(x.name for x in rs if x is not r)}", line=r.info.name_line)
    # data providers and contracts
    for e in elems:
        for c in e.classes():
            if (c.extends or "").lower() in DP_BASES:
                for m in c.methods:
                    if any(s.kind == "row_op" and s.data.get("call") in ("insert", "doinsert") and s.data.get("in_loop") for s in m.statements):
                        sink.add(e, "RPT-002", f"{c.name}.{m.name}", line=m.line_start)
                for a in c.attributes:
                    for func, argv in a.refs:
                        if func == "tablestr" and argv:
                            t = by_name.get(("AxTable", argv[0].lower()), [])
                            if t and (t[0].info.properties.get("TableType") or "").lower() == "inmemory":
                                sink.add(e, "RPT-005", f"{c.name} uses InMemory table {argv[0]}", line=a.line)
                contracts = [argv[0] for a in c.attributes if a.name.lower().startswith("srsreportparameter") for f, argv in a.refs if f == "classstr" and argv]
                for ct in contracts:
                    for ce in by_name.get(("AxClass", ct.lower()), []):
                        cmethods = {m.name.lower() for m in ce.methods()}
                        if "validate" not in cmethods:
                            sink.add(ce, "RPT-003", f"contract {ct} (used by {c.name}) has no validate()", line=ce.info.name_line)
            for m in c.methods:
                for a in m.attributes:
                    for func, argv in a.refs:
                        if func == "tablestr" and argv and a.name.lower().startswith("srsreportdataset"):
                            t = by_name.get(("AxTable", argv[0].lower()), [])
                            if t and (t[0].info.properties.get("TableType") or "").lower() == "inmemory":
                                sink.add(e, "RPT-005", f"{c.name}.{m.name} returns InMemory table {argv[0]}", line=a.line)
    return rows


# ----------------------------------------------------------------- package dependency audit


def dependency_analysis(models: list[dict[str, Any]], sink: DiagSink, standard_packages: set[str], elems: list[Elem],
                        by_name: dict[tuple[str, str], list[Elem]]) -> dict[str, Any]:
    """models: [{package, model, references, path, project_id, publisher}] -> graph facts + diagnostics."""
    packages_in_archive = {m["package"] for m in models if m.get("package")}
    std_lower = {s.lower() for s in standard_packages}
    graph: dict[str, set[str]] = defaultdict(set)
    for m in models:
        for ref in m.get("references") or []:
            if ref != m["package"]:
                graph[m["package"]].add(ref)
    missing = []
    for m in models:
        for ref in m.get("references") or []:
            if ref not in packages_in_archive and ref.lower() not in std_lower:
                missing.append((m, ref))
                sink.add(None, "PKG-001", f"{m['package']}/{m['model']} references {ref}", artifact_type="ModelDescriptor",
                         artifact_name=m["model"], package=m["package"], model=m["model"], path=m.get("path"), project_id=m.get("project_id"),
                         evidence=f"ModuleReferences contains '{ref}'")
    cycles = _cycles({k: {v for v in vs if v in packages_in_archive} for k, vs in graph.items()})
    for cyc in cycles:
        first = next((m for m in models if m["package"] == cyc[0]), None)
        sink.add(None, "PKG-002", " -> ".join(cyc + [cyc[0]]), artifact_type="Package", artifact_name=cyc[0], package=cyc[0],
                 model=first["model"] if first else None, path=first.get("path") if first else None,
                 project_id=first.get("project_id") if first else None, evidence="descriptor ModuleReferences cycle")
    # incorrect package references: an element of package A uses an element defined only in package B (in the archive)
    refs_of: dict[str, set[str]] = {p: set(graph.get(p, set())) for p in packages_in_archive}
    defined_in: dict[str, set[str]] = defaultdict(set)
    for e in elems:
        if not e.info.is_extension and e.package:
            defined_in[e.name.lower()].add(e.package)
    incorrect = []
    for e in elems:
        if not e.package or e.package not in packages_in_archive:
            continue
        for ttype, target, kind, _meta in e.info.refs:
            _check_ref(e, target, kind, defined_in, refs_of, sink, incorrect)
        for m in e.methods():
            for _rt, target, ln in m.references:
                _check_ref(e, target, "code_reference", defined_in, refs_of, sink, incorrect, ln)
        for c in e.classes():
            if c.extends:
                _check_ref(e, c.extends, "class_extends", defined_in, refs_of, sink, incorrect, c.line_start)
            ext = extension_target(c.attributes)
            if ext:
                _check_ref(e, ext[1], "coc_extension", defined_in, refs_of, sink, incorrect, c.line_start)
    # duplicates and collisions
    dup: dict[tuple[str, str], list[Elem]] = defaultdict(list)
    for e in elems:
        dup[(e.etype, e.name.lower())].append(e)
    duplicates = []
    for (etype, _n), es in dup.items():
        locs = {(x.package, x.model) for x in es}
        if len(es) > 1 and len(locs) > 1:
            rule = "PKG-006" if es[0].info.is_extension else "PKG-004"
            duplicates.append({"type": etype, "name": es[0].name, "locations": sorted(f"{p}/{m}" for p, m in locs)})
            for x in es:
                sink.add(x, rule, f"{etype} {x.name} also defined in {', '.join(sorted(f'{p}/{m}' for p, m in locs if (p, m) != (x.package, x.model)))}",
                         line=x.info.name_line)
    # naming prefix convention per model
    per_model: dict[tuple[str, str], list[Elem]] = defaultdict(list)
    for e in elems:
        if e.custom and not e.info.is_extension and e.etype not in ("AxLabelFile",):
            per_model[(e.package or "", e.model or "")].append(e)
    prefixes = {}
    for key, es in per_model.items():
        counts: dict[str, int] = defaultdict(int)
        for e in es:
            m = _PREFIX_RE.match(e.name)
            if m:
                counts[m.group(1)] += 1
        if not counts:
            continue
        pref, n = max(counts.items(), key=lambda kv: kv[1])
        prefixes[f"{key[0]}/{key[1]}"] = pref
        if n >= 3 and n / len(es) >= 0.6:
            for e in es:
                if not e.name.startswith(pref):
                    sink.add(e, "PKG-005", f"{e.etype} {e.name} (prevailing prefix in {key[0]}/{key[1]}: {pref})", line=e.info.name_line)
    return {"graph": {k: sorted(v) for k, v in graph.items()}, "missing": [(m["package"], m["model"], r) for m, r in missing],
            "cycles": cycles, "incorrect": incorrect, "duplicates": duplicates, "prefixes": prefixes}


def _check_ref(e: Elem, target: str | None, kind: str, defined_in: dict[str, set[str]], refs_of: dict[str, set[str]], sink: DiagSink,
               out: list, line: int | None = None) -> None:
    if not target:
        return
    homes = defined_in.get(target.lower())
    if not homes or e.package in homes:
        return
    allowed = refs_of.get(e.package, set())
    if not (homes & allowed):
        out.append({"element": e.name, "package": e.package, "target": target, "target_packages": sorted(homes), "kind": kind})
        sink.add(e, "PKG-003", f"{e.etype} {e.name} ({e.package}) -> {target} (defined in {', '.join(sorted(homes))}) via {kind}",
                 line=line or e.info.name_line, meta={"target_packages": sorted(homes)})


def _cycles(graph: dict[str, set[str]]) -> list[list[str]]:
    """Elementary cycles found by DFS (deduplicated by rotation); fine for package-sized graphs."""
    found: set[tuple[str, ...]] = set()
    out: list[list[str]] = []

    def dfs(start: str, node: str, path: list[str], seen: set[str]) -> None:
        for nxt in sorted(graph.get(node, set())):
            if nxt == start:
                cyc = path[:]
                k = cyc.index(min(cyc))
                norm = tuple(cyc[k:] + cyc[:k])
                if norm not in found:
                    found.add(norm)
                    out.append(list(norm))
            elif nxt not in seen and len(path) < 12:
                seen.add(nxt)
                dfs(start, nxt, path + [nxt], seen)
                seen.discard(nxt)

    for s in sorted(graph):
        dfs(s, s, [s], {s})
    return out


# ----------------------------------------------------------------------------- overlayering


def evaluate_overlayering(models: list[dict[str, Any]], elems: list[Elem], sink: DiagSink, standard_packages: set[str],
                          standard_publishers: set[str], standard_index: set[tuple[str, str]] | None) -> dict[str, Any]:
    std_lower = {s.lower() for s in standard_packages}
    pub_lower = {p.lower() for p in standard_publishers}
    overlay_models = []
    for m in models:
        pkg = (m.get("package") or "").lower()
        pub = (m.get("publisher") or "").lower()
        if pkg in std_lower and pub and pub not in pub_lower:
            overlay_models.append(m)
            sink.add(None, "XPP-OVL-001", f"model {m['model']} (publisher {m.get('publisher')}) is in standard package {m['package']}",
                     artifact_type="ModelDescriptor", artifact_name=m["model"], package=m["package"], model=m["model"], path=m.get("path"),
                     project_id=m.get("project_id"), evidence=f"ModelModule={m['package']}; Publisher={m.get('publisher')}")
    flagged = []
    overlay_keys = {(m["package"], m["model"]) for m in overlay_models}
    for e in elems:
        if e.info.is_extension:
            continue
        evidence = None
        if standard_index is not None and (e.etype, e.name.lower()) in standard_index and e.custom:
            evidence = "an element with the same type and name exists in the configured standard metadata (d365.packages_dir)"
        elif (e.package, e.model) in overlay_keys:
            evidence = "element of a customer model placed in a standard package"
        if evidence:
            flagged.append({"element": e.name, "type": e.etype, "evidence": evidence})
            sink.add(e, "XPP-OVL-002", f"{e.etype} {e.name}: {evidence}", line=e.info.name_line)
    return {"overlay_models": [f"{m['package']}/{m['model']}" for m in overlay_models], "flagged": flagged,
            "standard_metadata_available": standard_index is not None}
