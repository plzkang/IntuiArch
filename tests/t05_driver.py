"""Independent command schedules for T05 Model input traces."""
from intuiarch.contracts._hbm import ACT, PRE, RD, WR, REF, DONE, TAIL

IDLE = (0, 0, 0, 0)


def schedule(case, *, reorder=False, overlap=True, delay=0):
    """Test vector producer, separate from the checker. Pair distinct banks."""
    log, mem = [], {}
    queue = case["requests"].copy()

    def wait_until(edge):
        log.extend([IDLE] * (edge - len(log)))

    def maintenance():
        start = len(log)
        log.extend((REF, b << 8, 0, 0) for b in range(16))
        log.extend([IDLE] * 2)
        return start

    def transfer(req):
        while case["credit"][len(log)] == "0":
            log.append(IDLE)
        addr = req["addr"]
        if req["wr"]:
            mem[addr] = int(req["data"], 16)
        log.append((WR if req["wr"] else RD, addr, req["id"], mem.get(addr, 0)))

    if reorder:
        for i in range(0, len(queue), 2):
            first, second = queue[i:i+2]
            if not (first["fence"] or second["fence"]) and first["addr"] != second["addr"]:
                queue[i:i+2] = [second, first]
    start = maintenance()
    while len(log) < delay:
        wait_until(min(delay, start + 180))
        start = maintenance()
    while queue:
        if len(log) - start >= 160:
            start = maintenance()
        group = [queue.pop(0)]
        if overlap and queue and queue[0]["addr"] >> 8 != group[0]["addr"] >> 8:
            group.append(queue.pop(0))
        for req in group:
            wait_until(req["arrival"] + 1)
            log.extend([(ACT, req["addr"], 0, 0), IDLE])
        for i, req in enumerate(group):
            if i:
                log.extend([IDLE] * 2)
            transfer(req)
            if len(log) > 1025:
                return log  # Stop after the first deliberately late transfer.
        log.append(IDLE)
        for req in group:
            log.append((PRE, req["addr"], 0, 0))
        log.append(IDLE)
    return log + [(DONE, 0, 0, 0)] + [IDLE] * TAIL
