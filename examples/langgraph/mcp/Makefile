include ../../demo.mk


build: build-agent
build-x86: build-agent-x86
package: package-agent
clean: clean-agent

.PHONY: build-agent build-agent-x86 package-agent clean-agent
build-agent:
	$(MAKE) -C agent build
build-agent-x86:
	$(MAKE) -C agent build-x86
package-agent:
	$(MAKE) -C agent package
clean-agent:
	$(MAKE) -C agent clean
