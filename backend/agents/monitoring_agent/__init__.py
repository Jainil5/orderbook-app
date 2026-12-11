"""Daily monitoring agent: one morning-brief API over yesterday's numbers.

Sections are computed deterministically (sales day-over-day, best/worst
sellers, customer favourites, complaints from the reviews tables, receivables
movement, pipeline) and the LLM only words the brief. The facts are also
returned as `daily_facts` so the UI works when the model is unavailable.
"""
