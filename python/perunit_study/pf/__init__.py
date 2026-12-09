"""TR4 T4 handover to PowerFactory 2024: data out of the engine, PowerFactory results back in.

The subpackage only moves data. It writes the handover package (build
tables, modes, contingencies, sections, hourly curves, limits, engine
reference results, manifest), checks it before it is written
(:mod:`.selfcheck`), and puts PowerFactory exports beside the engine's
results (:mod:`.compare`). It solves nothing the study layer does not
already solve, and judges nothing anew: verdicts come from the formal
results and from :mod:`perunit_study.criteria` unchanged.

Nothing here has been run in PowerFactory.
"""
