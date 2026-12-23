"""The SOA and NS header the test zone files share."""

SOA = (
    "$TTL 3600\n"
    "@ IN SOA dns-server. admin. (\n"
    "    1       ; serial\n"
    "    900     ; refresh\n"
    "    300     ; retry\n"
    "    604800  ; expire\n"
    "    300     ; minimum TTL\n"
    ")\n"
    "@ IN NS dns-server.\n"
)
