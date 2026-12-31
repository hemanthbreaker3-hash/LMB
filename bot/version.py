def get_version() -> str:
    MAJOR = "4"
    MINOR = "0"
    PATCH = "0"
    STATE = "lambu"
    return f"v{MAJOR}.{MINOR}.{PATCH}-{STATE}"


if __name__ == "__main__":
    print(get_version())
