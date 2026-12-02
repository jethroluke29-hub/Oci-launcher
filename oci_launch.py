import base64, datetime, email.utils, hashlib, json, os, subprocess, tempfile, time, urllib.error, urllib.request

COMP_ID = "ocid1.compartment.oc1..aaaaaaaaiwf6kpfd3ffpv64qalq4nwzdsqipkg5n3ipxaq6up7jryz7dd7oq"
AD = "PjAS:AF-JOHANNESBURG-1-AD-1"
IMG_ID = "ocid1.image.oc1.af-johannesburg-1.aaaaaaaas7snuubnw6b7mi7d3sbmt7vr7i3jaireh4pvdcjzmhrjsw3zucsq"
HOST = "iaas.af-johannesburg-1.oraclecloud.com"
LOG = os.path.expanduser("~/oci-launch.log")

def log(msg):
    line = f"[{datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}] {msg}"
    print(line, flush=True)
    with open(LOG, "a") as f:
        f.write(line + "\n")

def load_cfg():
    cfg = {}
    with open(os.path.expanduser("~/.oci/config")) as f:
        for raw in f:
            s = raw.strip()
            if "=" in s and not s.startswith("["):
                k, v = s.split("=", 1)
                cfg[k.strip()] = v.strip()
    return cfg

def sign_request(cfg, method, path_and_query, body_bytes):
    dt = email.utils.formatdate(usegmt=True)
    hdrs = {"date": dt, "host": HOST}
    sign_list = ["date", "(request-target)", "host"]
    if method in ("POST", "PUT"):
        h = hashlib.sha256(body_bytes).digest()
        hdrs["x-content-sha256"] = base64.b64encode(h).decode()
        hdrs["content-length"] = str(len(body_bytes))
        sign_list += ["x-content-sha256", "content-length"]
    signing_str = "\n".join(
        f"(request-target): {method.lower()} {path_and_query}" if item == "(request-target)" else f"{item}: {hdrs[item]}"
        for item in sign_list
    )
    with tempfile.NamedTemporaryFile("wb", delete=False) as tf:
        tf.write(signing_str.encode())
        tf_path = tf.name
    try:
        sig_bin = subprocess.check_output(["openssl", "dgst", "-sha256", "-sign", cfg["key_file"], tf_path])
    finally:
        os.unlink(tf_path)
    sig_b64 = base64.b64encode(sig_bin).decode()
    key_id = f"{cfg['tenancy']}/{cfg['user']}/{cfg['fingerprint']}"
    auth = (
        f'Signature version="1",headers="{" ".join(sign_list)}",'
        f'keyId="{key_id}",algorithm="rsa-sha256",signature="{sig_b64}"'
    )
    out = {"Date": dt, "Host": HOST, "Authorization": auth}
    if method in ("POST", "PUT"):
        out["Content-Type"] = "application/json"
        out["x-content-sha256"] = hdrs["x-content-sha256"]
        out["Content-Length"] = hdrs["content-length"]
    return out

def req(cfg, method, pq, payload=None):
    body = b"" if payload is None else json.dumps(payload).encode()
    r = urllib.request.Request(f"https://{HOST}{pq}", data=(body if method in ("POST", "PUT") else None), headers=sign_request(cfg, method, pq, body), method=method)
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        txt = e.read().decode(errors="replace")
        try:
            return e.code, json.loads(txt)
        except Exception:
            return e.code, {"message": txt}

def find_subnet(cfg):
    code, data = req(cfg, "GET", f"/20160918/subnets?compartmentId={COMP_ID}")
    if code == 200 and isinstance(data, list):
        for s in data:
            if s.get("lifecycleState") == "AVAILABLE" and not s.get("prohibitPublicIpOnVnic", False):
                return s["id"]
        if data:
            return data[0]["id"]
    raise RuntimeError(f"Subnet lookup failed ({code}): {data}")

def existing_instance(cfg):
    code, data = req(cfg, "GET", f"/20160918/instances?compartmentId={COMP_ID}")
    if code == 200 and isinstance(data, list):
        for ins in data:
            if ins.get("displayName") == "hermes-relay2" and ins.get("lifecycleState") not in ("TERMINATED", "TERMINATING"):
                return ins
    return None

def main():
    cfg = load_cfg()
    ssh_pub = open(os.path.expanduser("~/.ssh/oracle_key.pub")).read().strip()
    subnet_id = find_subnet(cfg)
    log(f"Ready. Subnet={subnet_id}")
    attempt = 0
    while True:
        attempt += 1
        cur = existing_instance(cfg)
        if cur:
            log(f"SUCCESS: hermes-relay2 exists id={cur['id']} state={cur['lifecycleState']}")
            break
        payload = {
            "compartmentId": COMP_ID,
            "availabilityDomain": AD,
            "displayName": "hermes-relay2",
            "shape": "VM.Standard.A1.Flex",
            "shapeConfig": {"ocpus": 2, "memoryInGBs": 12},
            "sourceDetails": {"sourceType": "image", "imageId": IMG_ID, "bootVolumeSizeInGBs": 50},
            "createVnicDetails": {"subnetId": subnet_id, "assignPublicIp": True},
            "metadata": {"ssh_authorized_keys": ssh_pub},
        }
        code, resp = req(cfg, "POST", "/20160918/instances", payload)
        if code in (200, 201, 202):
            log(f"SUCCESS: Attempt {attempt} launched id={resp.get('id')} state={resp.get('lifecycleState')}")
            break
        msg = resp.get("message", str(resp))[:220]
        log(f"Attempt {attempt} failed (HTTP {code}): {msg}")
        time.sleep(300)

if __name__ == "__main__":
    main()
