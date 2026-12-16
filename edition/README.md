# Famulus Publishing — reading edition

Famulus Publishing is a brand of OpenScienceTechnology GmbH. This repository builds the reading edition at
https://publishing.lettre.ai from the versions of record on Zenodo.

- Every issue here is *published*: certified under the Famulus Certificate FC 1.0 by the independent checker
  (`checker/fc_check.py`) and archived on Zenodo with a DOI.
- The workflow (`.github/workflows/pages.yml`) fetches each issue from its Zenodo record, checks every file against
  Zenodo's md5 and the certificate's sha256, checks the counting mark, and places the page byte for byte. A file that
  does not check is not placed.
- In the browser, `/_famulus/verify.js` compares the page with the manifest archived on Zenodo.
- Cite the DOI. The reading edition is the counted address of the same bytes.
- `https://publishing.lettre.ai/fr/<address>` opens any `fr:` address of the Famulus reference notation: a document,
  page, paragraph or figure of an edition in its viewer, an issue of the house at its reading page. The table is
  `/fr/routes.json` (written by `famulus_reference.static_routes`), the script `/_famulus/fr-route.js`.

The repository is written by `tools/fp.py export` from the house repository of the publisher; changes are made there.
Licence of the issues: CC BY-NC-ND 4.0, as stated in each record.
