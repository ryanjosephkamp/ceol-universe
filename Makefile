# The checks and the setup of the CEOL Universe repository.
#
#   make check         the tests (the pipeline's and the kit's), the figure check
#                      (with the study pages' figures), the link check, and the scan
#   make link          link data/ and private/ into this checkout (run first in a worktree)
#   make examples      build the vetted example list: the whole list into private/,
#                      its draw and its floor per class into examples/;
#                      prints its sizes
#   make fixtures      rebuild site/fixtures and kit/fixtures from the release files
#   make checkpoint CUT=YYYY-MM-DD   a new checkpoint (pipeline/checkpoint/): steps 0
#                      to 11 into its own folder; resumes a stopped run; publishes nothing
#   make checkpoint-reproduce   rebuild the pin of November 14, 2026 from its
#                      archived inputs and hold every file to its recorded sha256
#   make archive-sync  copy the files an archive root lacks (its pending list) once
#                      it is mounted, re-hashed against the manifest
#   make archive-registry   archive the registry's pinned files that no root holds yet
#   make planted-check CUT=YYYY-MM-DD [EARLIER=YYYY-MM-DD,...] [LATER=YYYY-MM-DD]
#                      the planted-entry check on a pin's English Wiktionary
#                      entries (pipeline/checkpoint/planted.py); PIN= the pin's
#                      data folder (default data/), OUT= a private folder for
#                      the report, outside every repository, JOBS= inputs read
#                      at once (default 4); publishes nothing
#   make site          the site's tests and build, and the report's PDF (needs Node 22,
#                      pnpm, and Chrome)
#   make site-preview  the site built, its pages scanned, then uploaded as the
#                      review preview (needs a Cloudflare sign-in)
#   make site-production  the site built without the preview banner and noindex,
#                      its pages scanned, then uploaded to the project's main
#                      address (needs a Cloudflare sign-in; it needn't wait for
#                      the full dataset's release, see site/README.md)

PY ?= python3

.PHONY: test figures links scan check link examples fixtures site site-preview site-production \
	checkpoint checkpoint-reproduce archive-sync archive-registry planted-check

test:
	cd pipeline && $(PY) -m pytest -q -p no:cacheprovider -rs
	cd kit && $(PY) -m pytest -q

figures:
	cd pipeline && $(PY) -m research.verify_doc_numbers
	$(PY) tools/study_figures.py --check

links:
	$(PY) tools/check_links.py

scan:
	cd pipeline && $(PY) -m safeguards.scan

check: test figures links scan

link:
	sh tools/link.sh

examples:
	cd pipeline && $(PY) -m safeguards.examples

fixtures:
	$(PY) tools/build_fixtures.py

# the checkpoint command's settings (CEOL_PRIVATE_REGISTRY, CEOL_CHECKPOINTS,
# CEOL_PREVIOUS_PIN, CEOL_PREVIOUS_HISTORY, CEOL_EOL_REPO, CEOL_PRIVATE,
# CEOL_EVIDENCE_DIR) come from the environment: python3 -m checkpoint --help
checkpoint:
	@test -n "$(CUT)" || { echo "give the cut date: make checkpoint CUT=YYYY-MM-DD"; exit 2; }
	cd pipeline && $(PY) -m checkpoint run --cut $(CUT)

checkpoint-reproduce:
	cd pipeline && $(PY) -m checkpoint reproduce

archive-sync:
	cd pipeline && $(PY) -m checkpoint archive-sync

archive-registry:
	cd pipeline && $(PY) -m checkpoint archive-registry

# reads CEOL_PRIVATE_REGISTRY (the archive roots, the withheld lists) and
# CEOL_CHECKPOINTS (OUT's default); PIN and OUT are made absolute here
planted-check:
	@test -n "$(CUT)" || { echo "give the dump date: make planted-check CUT=YYYY-MM-DD [EARLIER=...] [LATER=...] [PIN=...] [OUT=...]"; exit 2; }
	cd pipeline && $(PY) -m checkpoint.planted --cut $(CUT) \
		$(if $(EARLIER),--earlier $(EARLIER)) $(if $(LATER),--later $(LATER)) \
		$(if $(PIN),--pin "$(abspath $(PIN))") $(if $(OUT),--out "$(abspath $(OUT))") \
		$(if $(JOBS),--jobs $(JOBS))

site:
	cd site && pnpm install --frozen-lockfile && pnpm test && pnpm build
	$(PY) tools/report_pdf.py

# the scan reads the built pages, which are what a deployment publishes
site-preview: site
	cd pipeline && $(PY) -m safeguards.scan ../site/dist
	cd site && pnpm exec wrangler pages deploy dist --project-name common-english-openlist --branch review

# the production build: no banner, no noindex; the production address is the project's main branch
site-production:
	cd site && pnpm install --frozen-lockfile && pnpm test && CEOL_PRODUCTION=1 pnpm build
	$(PY) tools/report_pdf.py
	cd pipeline && $(PY) -m safeguards.scan ../site/dist
	cd site && pnpm exec wrangler pages deploy dist --project-name common-english-openlist --branch main
