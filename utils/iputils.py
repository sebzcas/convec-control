import typing
import socket
import ipaddress


class IPUtils:
    @staticmethod
    def validate_ipaddress(s: str, ipv4_only: bool = False) -> bool:
        try:
            s = ipaddress.ip_address(s)
            if ipv4_only and s.version == 6:
                return False
        except ValueError:
            return False
        else:
            return True

    @staticmethod
    def get_local_ipaddress() -> str:
        ip = "127.0.0.1"
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        except OSError:
            return ip
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        except Exception as e:
            _ = e
        finally:
            s.close()
        return ip

    @staticmethod
    def validate_netmask(s: typing.Union[str, int]) -> bool:
        try:
            ipv4 = str(ipaddress.ip_address(s))
        except ValueError:
            return False
        if ipv4.count(":"):
            return False
        try:
            ss = [bin(int(x)).replace('0b', '') for x in ipv4.split(".") if x.isdigit()]
        except ValueError:
            return False
        if len(ss) != 4:
            return False
        return "".join(ss).find('01') == -1

    @staticmethod
    def private_ipv4_class(s: str) -> typing.Optional[str]:
        if s.startswith("10."):  # A: 10.0.0.0 ~ 10.255.255.255
            return "A"
        if s.startswith("192.168"):  # C: 192.168.0.0 ~ 192.168.255.255
            return "C"
        if 2886729728 <= int.from_bytes(socket.inet_aton(s), "big") <= 2887778303:  # B: 172.16.0.0 ~ 172.31.255.255
            return "B"
        return None


if __name__ == '__main__':
    # print(IPUtils.validate_ipaddress("192.168.0.1"))
    # print(IPUtils.validate_ipaddress("192.168.0.1.1"))
    # print(IPUtils.validate_ipaddress("  "))
    print(IPUtils.get_local_ipaddress())
