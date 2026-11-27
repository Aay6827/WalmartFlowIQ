import argparse

from .generator import GenConfig, generate, write_dataset


def main() -> None:
    p = argparse.ArgumentParser(description="Generate WalmartFlowIQ synthetic data")
    p.add_argument("--out", default="data/synth")
    p.add_argument("--seed", type=int, default=42)
    p.add_argument("--items", type=int, default=30)
    p.add_argument("--days", type=int, default=90)
    a = p.parse_args()
    ds = generate(GenConfig(seed=a.seed, n_items=a.items, days=a.days))
    print(write_dataset(ds, a.out))


if __name__ == "__main__":
    main()