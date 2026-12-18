"""OPC UA client: connect to any process, browse its tags, read them, write setpoints, record what it reads.

Process-agnostic: it learns the tags by browsing (Objects, skipping the server's own nodes), with each
variable's description, engineering units, range and whether this client may write it.
If the server has a variable called ClientHeartbeat (the convention of our simulations), the link writes
an increasing counter to it every poll, and its name to ClientName, so the process knows a client is alive.
The asyncio client runs in its own thread; the web server calls the thread-safe methods below.
"""
import asyncio
import datetime as dt
import os
import threading
import time
from collections import deque

from asyncua import Client, ua

CLIENT_NAME = "APC tool"
MAX_ROWS = 200_000          # recording, about 55 h at 1 s
NUMERIC = {ua.VariantType.Double, ua.VariantType.Float, ua.VariantType.Int16, ua.VariantType.Int32, ua.VariantType.Int64,
           ua.VariantType.UInt16, ua.VariantType.UInt32, ua.VariantType.UInt64, ua.VariantType.Byte, ua.VariantType.SByte}
BAD_TEXT = {
    "BadUserAccessDenied": "the server refused the write (access denied; the process may be in Local mode)",
    "BadNotWritable": "this tag is read-only",
    "BadOutOfRange": "the value is outside the tag's range",
    "BadTypeMismatch": "the value has the wrong type for this tag",
}


def _ts(dv):
    t = dv.SourceTimestamp or dv.ServerTimestamp
    return t.replace(tzinfo=dt.timezone.utc).timestamp() if t and t.tzinfo is None else t.timestamp() if t else time.time()


class Link:
    def __init__(self):
        self.lock = threading.RLock()
        self.endpoint = ""
        self.status, self.message = "disconnected", "Not connected."
        self.tags, self.values = [], {}
        self.rows = deque(maxlen=MAX_ROWS)
        self.row_ids = []
        self.poll_s = 1.0
        self.last_read = None
        self._loop = self._thread = None
        self._want = False
        self._client = None
        self._nodes = {}
        self.rec_path = None            # the recording is also appended to this CSV, and read back at start
        self._pending = None            # rows read back from it, placed once the tags are known

    # ---- the recording on disk -------------------------------------------
    @staticmethod
    def _head(t):
        return (f"{t['name']} [{t['unit']}]" if t["unit"] else t["name"]).replace(",", " ")

    @staticmethod
    def _line(ts, vals):
        stamp = dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
        return stamp + "," + ",".join("" if v is None else f"{v:.6g}" for v in vals) + "\n"

    def preload(self):
        """At start: read the saved recording; its rows go in front of the new ones once connected."""
        if not self.rec_path or not os.path.exists(self.rec_path):
            return 0
        with open(self.rec_path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        if len(lines) < 2:
            return 0
        heads, rows = lines[0].split(",")[1:], []
        for ln in lines[1:]:
            parts = ln.split(",")
            try:
                ts = dt.datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S.%f").replace(tzinfo=dt.timezone.utc).timestamp()
                rows.append((ts, [float(p) if p not in ("", "None") else None for p in parts[1:]]))
            except (ValueError, IndexError):
                continue
        self._pending = (heads, rows)
        return len(rows)

    def _rotate(self):
        if self.rec_path and os.path.exists(self.rec_path) and os.path.getsize(self.rec_path) > 0:
            base, ext = os.path.splitext(self.rec_path)
            os.replace(self.rec_path, f"{base}-{time.strftime('%Y%m%d-%H%M%S')}{ext}")

    def _rewrite(self):
        """The whole recording to the file, under the current tags' header."""
        if not self.rec_path:
            return
        byid = {t["id"]: t for t in self.tags}
        os.makedirs(os.path.dirname(self.rec_path), exist_ok=True)
        tmp = self.rec_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("timestamp," + ",".join(self._head(byid[i]) for i in self.row_ids) + "\n")
            f.writelines(self._line(ts, vals) for ts, vals in self.rows)
        os.replace(tmp, self.rec_path)

    def _append(self, ts, vals):
        if self.rec_path:
            try:
                with open(self.rec_path, "a", encoding="utf-8") as f:
                    f.write(self._line(ts, vals))
            except OSError:
                pass

    def _start_recording(self, tags_changed):
        """Called once the tags are known: put back the saved rows if they fit these tags, else start a new file."""
        byid = {t["id"]: t for t in self.tags}
        if self._pending is not None:
            heads, rows = self._pending
            self._pending = None
            col = {h: k for k, h in enumerate(heads)}
            idx = [col.get(self._head(byid[i])) for i in self.row_ids]
            if any(k is not None for k in idx):
                first = self.rows[0][0] if self.rows else float("inf")
                old = [(ts, [vals[k] if k is not None and k < len(vals) else None for k in idx]) for ts, vals in rows if ts < first]
                self.rows.extendleft(reversed(old[-(self.rows.maxlen - len(self.rows)):]))
                if heads != [self._head(byid[i]) for i in self.row_ids]:
                    self._rotate()
                self._rewrite()
                return
        if tags_changed or not (self.rec_path and os.path.exists(self.rec_path)):
            self._rotate()
            self._rewrite()

    # ---- called from the web server ------------------------------------
    def connect(self, endpoint):
        endpoint = (endpoint or "").strip()
        if not endpoint.startswith("opc.tcp://"):
            raise ValueError("The endpoint starts with opc.tcp://, for example opc.tcp://localhost:4840/flowreactor/")
        self.disconnect()
        with self.lock:
            self.endpoint, self._want = endpoint, True
            self.status, self.message = "connecting", f"Connecting to {endpoint}…"
            self.tags, self.values, self.row_ids = [], {}, []
            self.rows.clear()
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._loop.run_until_complete, args=(self._keep_connected(),),
                                        daemon=True, name="opcua-link")
        self._thread.start()

    def disconnect(self):
        with self.lock:
            self._want = False
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=8)
        with self.lock:
            if self.status != "disconnected":
                self.status, self.message = "disconnected", "Disconnected."
        self._thread = None

    def write(self, tag_id, value):
        with self.lock:
            tag = next((t for t in self.tags if t["id"] == tag_id), None)
            if self.status != "connected" or not self._loop:
                raise ValueError("Not connected.")
        if tag is None:
            raise ValueError("Unknown tag.")
        fut = asyncio.run_coroutine_threadsafe(self._write(tag, value), self._loop)
        return fut.result(timeout=8)

    def snapshot(self):
        with self.lock:
            span = (self.rows[-1][0] - self.rows[0][0]) if len(self.rows) > 1 else 0
            return {"endpoint": self.endpoint, "status": self.status, "message": self.message,
                    "tags": self.tags, "values": self.values, "last_read": self.last_read, "poll_s": self.poll_s,
                    "recording": {"rows": len(self.rows), "span_s": span, "tags": len(self.row_ids),
                                  "t0": self.rows[0][0] if self.rows else None,
                                  "t1": self.rows[-1][0] if self.rows else None}}

    def clear_recording(self):
        with self.lock:
            self.rows.clear()
            self._rotate()                  # the cleared rows stay on disk, under the clearing time
            if self.tags:
                self._rewrite()

    def recording_csv(self, min_rows=1):
        """The recording as CSV text: a timestamp column (process time, UTC) and one column per numeric tag."""
        with self.lock:
            if not self.rows:
                raise ValueError("Nothing recorded.")
            if len(self.rows) < min_rows:
                raise ValueError(f"Too few samples: {len(self.rows)} recorded, Modeling needs {min_rows}.")
            byid = {t["id"]: t for t in self.tags}
            heads = []
            for i in self.row_ids:
                t = byid[i]
                heads.append(f"{t['name']} [{t['unit']}]" if t["unit"] else t["name"])
            lines = ["timestamp," + ",".join(h.replace(",", " ") for h in heads)]
            for ts, vals in self.rows:
                stamp = dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
                lines.append(stamp + "," + ",".join("" if v is None else f"{v:.6g}" for v in vals))
        return "\n".join(lines) + "\n"

    # ---- the client thread ---------------------------------------------
    async def _keep_connected(self):
        while self._want:
            try:
                await self._session()
            except Exception as e:      # server gone, refused, timed out: report and retry
                with self.lock:
                    if self._want:
                        self.status = "error"
                        self.message = f"Can't reach {self.endpoint}: {_short(e)}. Retrying every 5 s."
            for _ in range(50):
                if not self._want:
                    break
                await asyncio.sleep(0.1)
        self._client = None

    async def _session(self):
        client = Client(self.endpoint, timeout=5)
        client.name = CLIENT_NAME
        async with client:
            self._client = client
            tags, nodes = await self._browse(client)
            byname = {t["name"]: t for t in tags}
            with self.lock:
                self.tags, self._nodes = tags, nodes
                ids = [t["id"] for t in tags if t["numeric"] and t["name"] != "ClientHeartbeat"]
                changed = ids != self.row_ids
                if changed:
                    self.row_ids = ids
                    self.rows.clear()
                try:
                    self._start_recording(changed)
                except OSError:
                    pass
                self.status = "connected"
                self.message = f"Connected to {self.endpoint}: {len(tags)} tags."
            if "ClientName" in byname:
                await self._raw_write(byname["ClientName"], CLIENT_NAME)
            hb, count = byname.get("ClientHeartbeat"), 0
            order = [t["id"] for t in tags]
            while self._want:
                dvs = await client.read_attributes([nodes[i] for i in order], ua.AttributeIds.Value)
                vals = {}
                for i, dv in zip(order, dvs):
                    ok = dv.StatusCode is None or dv.StatusCode.is_good()
                    v = dv.Value.Value if ok and dv.Value is not None else None
                    if isinstance(v, (dt.datetime,)):
                        v = v.isoformat()
                    elif v is not None and not isinstance(v, (int, float, str, bool)):
                        v = str(v)
                    vals[i] = {"v": v, "ts": _ts(dv), "ok": ok}
                with self.lock:
                    self.values, self.last_read = vals, time.time()
                    # the row's time: the median source timestamp of the recorded tags (process time, not ours)
                    stamps = sorted(vals[i]["ts"] for i in self.row_ids) or [time.time()]
                    latest = stamps[len(stamps) // 2]
                    row = [vals[i]["v"] if isinstance(vals[i]["v"], (int, float)) and not isinstance(vals[i]["v"], bool)
                           else None for i in self.row_ids]
                    if not self.rows or latest > self.rows[-1][0]:
                        self.rows.append((latest, row))
                        self._append(latest, row)
                if hb:
                    count = (count + 1) % 4_000_000_000
                    await self._raw_write(hb, count)
                await asyncio.sleep(self.poll_s)

    async def _browse(self, client):
        tags, nodes = [], {}

        async def walk(node, path, depth):
            for child in await node.get_children(refs=ua.ObjectIds.HierarchicalReferences):
                if child.nodeid.NamespaceIndex == 0:
                    continue          # the server's own nodes
                cls = await child.read_node_class()
                name = (await child.read_browse_name()).Name
                if cls == ua.NodeClass.Object and depth < 8:
                    await walk(child, path + [name], depth + 1)
                elif cls == ua.NodeClass.Variable:
                    tags.append(await self._describe(child, path + [name]))
                    nodes[tags[-1]["id"]] = child

        await walk(client.nodes.objects, [], 0)
        return tags, nodes

    async def _describe(self, node, path):
        desc = await _safe(node.read_description())
        vt = await _safe(node.read_data_type_as_variant_type())
        access = await _safe(node.get_user_access_level()) or set()
        unit, lo, hi = "", None, None
        for p in await node.get_properties():
            pname = (await p.read_browse_name()).Name
            val = await _safe(p.read_value())
            if pname == "EngineeringUnits" and val is not None:
                unit = val.DisplayName.Text or ""
            elif pname == "EURange" and val is not None:
                lo, hi = val.Low, val.High
        return {"id": node.nodeid.to_string(), "name": path[-1], "path": "/".join(path), "folder": "/".join(path[:-1]),
                "desc": desc.Text if desc and desc.Text else "", "unit": unit, "lo": lo, "hi": hi,
                "type": vt.name if vt else "", "numeric": vt in NUMERIC,
                "writable": ua.AccessLevel.CurrentWrite in access}

    async def _raw_write(self, tag, value):
        vt = ua.VariantType[tag["type"]] if tag["type"] else None
        await self._nodes[tag["id"]].write_value(ua.DataValue(ua.Variant(value, vt)))

    async def _write(self, tag, value):
        if tag["numeric"]:
            try:
                value = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"Enter a number for {tag['name']}.")
            if tag["type"] not in ("Double", "Float"):
                value = int(round(value))
        elif tag["type"] == "Boolean":
            value = str(value).strip().lower() in ("1", "true", "yes", "on")
        try:
            await self._raw_write(tag, value)
        except ua.UaStatusCodeError as e:
            code = type(e).__name__
            raise ValueError(f"{tag['name']} not written: {BAD_TEXT.get(code, code)}.")
        return value


async def _safe(coro):
    try:
        return await coro
    except Exception:
        return None


def _short(e):
    text = str(e) or type(e).__name__
    return "connection refused" if "refused" in text.lower() or isinstance(e, ConnectionRefusedError) else \
        "timed out" if isinstance(e, (TimeoutError, asyncio.TimeoutError)) else text[:120]
