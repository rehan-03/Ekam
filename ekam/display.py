def date_label(value):
    return f"{value.day} {value:%b %Y}"


def time_label(value):
    return value.strftime("%I:%M %p").lstrip("0").replace(":00 ", " ")
