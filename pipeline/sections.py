"""Rank Markdown sections for a release fact, keeping the heading with the passage."""
import re


def terms(text):
    return {x[:6] for x in re.findall(r"[^\W_]{3,}", text.casefold())}


def passages(text, query, limit=2, anchor="", preferred=()):
    lines = text.splitlines()
    heads = [i for i, line in enumerate(lines) if re.match(r"^#{1,6}\s", line)]
    starts = sorted(set([0, *heads, len(lines)]))
    ranked = []
    for number, (begin, end) in enumerate(zip(starts, starts[1:])):
        heading = lines[begin]
        title_score = len(terms(heading) & query)
        def relevance(i):
            words = terms(lines[i])
            return len(words & query) / max(3, len(words)) ** .5
        best = max(range(begin, end), key=relevance)
        score = relevance(best) + .6 * title_score
        section = "\n".join(lines[begin:end])
        if anchor and anchor in section:
            score += 100
            best = begin + section[:section.index(anchor)].count("\n")
        if number in preferred:
            score += 50
        left, right = begin, end
        if sum(len(line) + 1 for line in lines[begin:end]) > 4500:
            left, right = best, best + 1
            while left > begin or right < end:
                lo, hi = max(begin, left - 1), min(end, right + 1)
                if sum(len(line) + 1 for line in lines[lo:hi]) > 4500:
                    break
                left, right = lo, hi
        ranked.append((score, {"number": number, "heading": heading, "line": left + 1, "text": "\n".join(lines[left:right])}))
    return sorted(ranked, key=lambda pair: -pair[0])[:limit]
