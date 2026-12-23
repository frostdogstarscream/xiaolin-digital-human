"""Conservative contact handling after the normal access check in the M3.1 candidate."""
import re


def missing_contact(query, evidence):
    if not re.search(r"电话|手机号|联系电话|联系方式|热线|座机", query):
        return False
    return not any(re.search(r"(?:电话|手机|联系|热线|座机)[^。\n]{0,12}[\d][\d -]{5,}\d", row["content"])
                   for row in evidence)
