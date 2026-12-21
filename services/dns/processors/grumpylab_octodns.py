"""octoDNS processors shipped by the core.

`scripts/octodns` puts this folder on PYTHONPATH, so a configuration names a
processor in `services/dns/config.yaml` as `class: grumpylab_octodns.<Name>`.
"""

from octodns.processor.base import BaseProcessor, ProcessorException
from octodns.record.change import Delete


class NoDeletes(BaseProcessor):
    """Fail a plan that deletes any record, and name each one.

    A provider's zone can hold records octoDNS does not manage. One left out of
    the zone file, or renamed, shows up as a Delete, and an apply removes it.
    Records marked `octodns: ignored: true` never reach the plan, so they are
    not counted.

        processors:
          no-deletes:
            class: grumpylab_octodns.NoDeletes
        zones:
          example.net.:
            processors: [no-deletes]
    """

    def process_plan(self, plan, sources, target, lenient=False):
        if plan is None:
            return plan
        deletes = [change for change in plan.changes if isinstance(change, Delete)]
        if deletes:
            names = ", ".join(
                f"{change.existing.fqdn} {change.existing._type}" for change in deletes
            )
            raise ProcessorException(
                f"{self.id}: the plan for {target.id} deletes {len(deletes)} "
                f"record(s): {names}. Add them to the zone file, or mark a record "
                "kept by another tool `octodns: ignored: true`."
            )
        return plan
