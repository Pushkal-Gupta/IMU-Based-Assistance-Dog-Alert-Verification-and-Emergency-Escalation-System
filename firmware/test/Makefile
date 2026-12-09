# Host build of the collar's algorithmic core.
#
# The feature extractor, the forest walker and the verification gate are
# deliberately free of Arduino/ESP-IDF headers, so they compile with any C99
# compiler and can be tested on a laptop against golden vectors from the real
# dataset.
#
#   make run      build and run the tests
#   make clean
#
# Regenerate the vectors after retraining:
#   python ../../ml/scripts/make_firmware_vectors.py

CC      ?= cc
CFLAGS  ?= -std=c99 -O2 -Wall -Wextra -Wpedantic -Wshadow -Wconversion \
           -Wno-sign-conversion -Wno-float-conversion
LDFLAGS ?= -lm

SRC_DIR := ../collar/src
SOURCES := test_native.c \
           $(SRC_DIR)/ca_features.c \
           $(SRC_DIR)/ca_forest.c \
           $(SRC_DIR)/ca_verify.c \
           $(SRC_DIR)/ca_ring.c
HEADERS := $(SRC_DIR)/ca_features.h \
           $(SRC_DIR)/ca_forest.h \
           $(SRC_DIR)/ca_verify.h \
           $(SRC_DIR)/ca_ring.h \
           $(SRC_DIR)/model.h

BINARY  := test_native
VECTORS := vectors.bin

.PHONY: all run clean

all: $(BINARY)

$(BINARY): $(SOURCES) $(HEADERS)
	$(CC) $(CFLAGS) -o $@ $(SOURCES) $(LDFLAGS)

# parity.log is kept: the paper reads the measured C/Python agreement from it.
run: $(BINARY) $(VECTORS)
	./$(BINARY) $(VECTORS) > parity.log; status=$$?; cat parity.log; exit $$status

$(VECTORS):
	@echo "vectors.bin is missing -- generate it with:"
	@echo "  python ../../ml/scripts/make_firmware_vectors.py"
	@false

clean:
	rm -f $(BINARY) bench bench_direct test_ta bench_ta

# --- benchmark ------------------------------------------------------------ #
BENCH_SOURCES := bench.c $(SRC_DIR)/ca_features.c $(SRC_DIR)/ca_forest.c

.PHONY: bench bench-direct
bench: $(BENCH_SOURCES) $(HEADERS)
	$(CC) $(CFLAGS) -o bench $(BENCH_SOURCES) $(LDFLAGS)
	./bench bench.json

bench-direct: $(BENCH_SOURCES) $(HEADERS)
	$(CC) $(CFLAGS) -DCA_DFT_DIRECT_TRIG -o bench_direct $(BENCH_SOURCES) $(LDFLAGS)
	./bench_direct bench_direct.json

# --- turn-angle detector (ca_turn_angle.c) -------------------------------- #
# Separate from `run`: parity against ml/canine_alert/turn_angle.py on all 78
# recordings (ta_parity.log), host cost (ta_bench.json), and the ESP32 estimate
# plus everything else in ta_embedded.json.  Regenerate the vectors with
#   python ../../ml/scripts/export_ta_vectors.py
PYTHON     ?= $(if $(wildcard ../../.venv/bin/python),../../.venv/bin/python,python3)
TA_VECTORS := ta_vectors.bin
TA_SOURCES := $(SRC_DIR)/ca_turn_angle.c
TA_HEADERS := $(SRC_DIR)/ca_turn_angle.h $(SRC_DIR)/ca_features.h

.PHONY: ta
test_ta: test_ta.c $(TA_SOURCES) $(SRC_DIR)/ca_verify.c $(TA_HEADERS) $(SRC_DIR)/ca_verify.h
	$(CC) $(CFLAGS) -o $@ test_ta.c $(TA_SOURCES) $(SRC_DIR)/ca_verify.c $(LDFLAGS)

bench_ta: bench_ta.c $(TA_SOURCES) $(TA_HEADERS)
	$(CC) $(CFLAGS) -o $@ bench_ta.c $(TA_SOURCES) $(LDFLAGS)

$(TA_VECTORS):
	@echo "ta_vectors.bin is missing -- generate it with:"
	@echo "  python ../../ml/scripts/export_ta_vectors.py"
	@false

ta: test_ta bench_ta $(TA_VECTORS)
	./test_ta $(TA_VECTORS) > ta_parity.log; status=$$?; cat ta_parity.log; test $$status -eq 0
	./bench_ta $(TA_VECTORS) ta_bench.json
	$(PYTHON) ../../tools/esp32_cycle_estimate.py --turn-angle
