"""Synthetic demo module for Monitor sample workspace."""


def hello(name: str = "Monitor") -> str:
    """Return a greeting for the demo task."""
    return f"Hello, {name}!"


if __name__ == "__main__":
    print(hello())
