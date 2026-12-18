ARGS ?=

.PHONY: verify verify-e2e logs cleanup package import-logs

verify:
	"$(CURDIR)/verify.sh" $(ARGS)

verify-e2e:
	"$(CURDIR)/verify_e2e.sh" $(ARGS)

logs:
	"$(CURDIR)/logs.sh" $(ARGS)

cleanup:
	"$(CURDIR)/cleanup.sh" $(ARGS)

package:
	"$(CURDIR)/cloud/build-package.sh" $(ARGS)

import-logs:
	"$(CURDIR)/cloud/import-logs.sh" $(ARGS)
