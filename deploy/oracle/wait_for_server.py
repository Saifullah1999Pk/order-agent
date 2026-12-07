"""Asks Oracle Cloud for the free ARM server once a minute until it has room, then prints its public IP.

Why: new Always Free accounts often get "Out of capacity for shape VM.Standard.A1.Flex" (Dubai, 2026-12-08,
both 4 and 2 OCPUs). Machines free up during the day; this tries the same server the console form would make.

Needs ~/.oci/config (Oracle console: profile -> API keys -> Add API key; docs/deployment.md) and the VCN made by
the console's VCN wizard (a subnet whose name starts with "public subnet"). Run from the order-agent folder:

    uv run --with oci python deploy/oracle/wait_for_server.py --ssh-key path/to/ssh-key.key.pub

Stops by itself when the server exists, or with Ctrl+C. Sizes are tried biggest first, all within Always Free.
"""

import argparse
import sys
import time
from pathlib import Path

import oci

NAME = "order-agent"
SHAPE = "VM.Standard.A1.Flex"
SIZES = [(4, 24), (2, 12)]  # (OCPUs, GB): the Always Free allowance, then half of it
WAIT_S = 60


def log(text: str) -> None:
    print(time.strftime("%H:%M:%S"), text, flush=True)


def public_ip(compute, network, compartment: str, instance_id: str) -> str:
    for attachment in compute.list_vnic_attachments(compartment, instance_id=instance_id).data:
        vnic = network.get_vnic(attachment.vnic_id).data
        if vnic.public_ip:
            return vnic.public_ip
    return "(no public IP yet: see the instance page)"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--ssh-key", required=True, type=Path, help="the PUBLIC key file (.pub) for the server")
    args = parser.parse_args()
    ssh_key = args.ssh_key.read_text(encoding="utf-8").strip()
    if not ssh_key.startswith("ssh-"):
        sys.exit(f"{args.ssh_key} is not a public key (it should start with ssh-rsa or ssh-ed25519)")

    config = oci.config.from_file()
    compartment = config["tenancy"]  # the root compartment, where the console put everything
    compute = oci.core.ComputeClient(config)
    network = oci.core.VirtualNetworkClient(config)
    identity = oci.identity.IdentityClient(config)

    for instance in compute.list_instances(compartment, display_name=NAME).data:
        if instance.lifecycle_state not in ("TERMINATED", "TERMINATING"):
            log(f"{NAME} already exists ({instance.lifecycle_state}): {public_ip(compute, network, compartment, instance.id)}")
            return 0

    domains = [d.name for d in identity.list_availability_domains(compartment).data]
    subnets = [s for s in network.list_subnets(compartment).data if s.display_name.lower().startswith("public subnet")]
    if not subnets:
        sys.exit("No subnet named 'public subnet...': make the VCN with the console's VCN wizard first")
    images = compute.list_images(
        compartment, operating_system="Canonical Ubuntu", operating_system_version="24.04", shape=SHAPE,
        sort_by="TIMECREATED", sort_order="DESC",
    ).data
    image = next((i for i in images if "minimal" not in i.display_name.lower()), None)
    if image is None:
        sys.exit("No Canonical Ubuntu 24.04 image for the ARM shape in this region")
    log(f"Image {image.display_name}; subnet {subnets[0].display_name}; domains {', '.join(domains)}")

    attempt = 0
    while True:
        attempt += 1
        for domain in domains:
            for ocpus, memory in SIZES:
                details = oci.core.models.LaunchInstanceDetails(
                    compartment_id=compartment,
                    availability_domain=domain,
                    display_name=NAME,
                    shape=SHAPE,
                    shape_config=oci.core.models.LaunchInstanceShapeConfigDetails(ocpus=ocpus, memory_in_gbs=memory),
                    source_details=oci.core.models.InstanceSourceViaImageDetails(image_id=image.id),
                    create_vnic_details=oci.core.models.CreateVnicDetails(subnet_id=subnets[0].id, assign_public_ip=True),
                    metadata={"ssh_authorized_keys": ssh_key},
                )
                try:
                    instance = compute.launch_instance(details).data
                except oci.exceptions.ServiceError as error:
                    if "capacity" in str(error.message).lower():
                        continue  # the usual answer: try the next size, then wait
                    if error.status == 429:
                        log("Oracle says too many requests; waiting longer")
                        time.sleep(WAIT_S * 3)
                        continue
                    raise
                log(f"Got it: {ocpus} OCPUs, {memory} GB. Starting up...")
                instance = oci.wait_until(compute, compute.get_instance(instance.id), "lifecycle_state", "RUNNING",
                                          max_wait_seconds=900).data
                log(f"RUNNING. Public IP: {public_ip(compute, network, compartment, instance.id)}")
                return 0
        log(f"Attempt {attempt}: out of capacity for every size; trying again in {WAIT_S} s")
        time.sleep(WAIT_S)


if __name__ == "__main__":
    sys.exit(main())
