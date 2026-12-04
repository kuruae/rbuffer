GREEN  = \033[0;32m
YELLOW = \033[0;33m
RED    = \033[0;31m
RESET  = \033[0m

CXX      = clang++
CXXFLAGS = -Wall -Wextra -Werror -std=c++23 -pthread -O3 -DNDEBUG -march=native -g -I./includes
PROFILE_FLAGS = -fno-omit-frame-pointer

NAME     = rbuf

SRC_DIR  = src
OBJ_DIR  = obj

SRC_FILES = $(shell find $(SRC_DIR) -name "*.cpp")
OBJ_FILES = $(SRC_FILES:$(SRC_DIR)/%.cpp=$(OBJ_DIR)/%.o)

all: $(NAME)

$(NAME): $(OBJ_FILES)
	@$(CXX) $(CXXFLAGS) -o $(NAME) $(OBJ_FILES)
	@printf "$(GREEN)$(NAME) built successfully!\n$(RESET)"

$(OBJ_DIR)/%.o: $(SRC_DIR)/%.cpp
	@mkdir -p $(dir $@)
	@printf "$(YELLOW)Compiling $<...$(RESET)\n"
	@$(CXX) $(CXXFLAGS) -c $< -o $@

clangd: clean
	@which bear >/dev/null 2>&1 || { printf "$(RED)Error: bear is not installed.\n$(RESET)"; exit 1; }
	@printf "$(GREEN)Generating compile_commands.json...\n$(RESET)"
	@bear -- $(MAKE) all

clean:
	@printf "$(RED)Cleaning object files...\n$(RESET)"
	@rm -rf $(OBJ_DIR)

fclean: clean
	@printf "$(RED)Removing binary...\n$(RESET)"
	@rm -f $(NAME)
	@rm -f compile_commands.json

IMPLS  = lock naive boost padded shadow
FAST_IMPLS = boost padded shadow
TRIALS ?= 15
BENCH  ?= results/bench.csv

verify: $(NAME)
	@for impl in $(IMPLS); do \
		./rbuf $$impl verify || exit 1; \
	done

bench: $(NAME)
	@mkdir -p $(dir $(BENCH))
	@printf "trial,impl,mode,metric,value\n" > $(BENCH)
	@set -o pipefail; for trial in $$(seq 1 $(TRIALS)); do \
		for impl in $$(shuf -e $(IMPLS)); do \
			for mode in latency throughput; do \
				./rbuf $$impl $$mode | sed "s/^/$$trial,/" >> $(BENCH) || exit 1; \
			done; \
		done; \
	done
	@printf "$(GREEN)Benchmarks written to $(BENCH)$(RESET)\n"

bench-paced: $(NAME)
	@mkdir -p results
	@printf "trial,impl,mode,metric,value\n" > results/paced.csv
	@set -o pipefail; for trial in $$(seq 1 $(TRIALS)); do \
		for impl in $$(shuf -e $(FAST_IMPLS)); do \
			./rbuf $$impl paced | sed "s/^/$$trial,/" >> results/paced.csv || exit 1; \
		done; \
	done
	@printf "$(GREEN)Paced latency written to results/paced.csv$(RESET)\n"

profile: CXXFLAGS += $(PROFILE_FLAGS)
profile: re

perf-throughput:
	@for impl in $(IMPLS); do \
		perf stat -r 3 -C 2,4 --per-core \
			-e cycles,instructions,branch-misses,L1-dcache-load-misses \
			./rbuf $$impl throughput; \
	done

perf-latency:
	@for impl in $(IMPLS); do \
		perf stat -r 3 -C 2,4 --per-core \
			-e cycles,instructions,branch-misses,L1-dcache-load-misses \
			./rbuf $$impl latency; \
	done

re: fclean all

.PHONY: all clean fclean re clangd verify bench bench-paced profile perf-latency perf-throughput
