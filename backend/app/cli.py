import argparse
import getpass
import sys
import warnings

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .db import get_engine
from .services import AccountConflict, bootstrap_admin


def interactive_bootstrap() -> int:
    if not sys.stdin.isatty():
        print("请在交互式终端中初始化管理员。", file=sys.stderr)
        return 1
    try:
        username = input("管理员用户名: ").strip()
        email = input("管理员邮箱: ").strip()
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("管理员密码: ")
            confirmation = getpass.getpass("确认密码: ")
        if password != confirmation:
            print("两次输入的密码不一致。", file=sys.stderr)
            return 1
        with Session(get_engine(), expire_on_commit=False) as db:
            result = bootstrap_admin(db, username, email, password)
    except (KeyboardInterrupt, EOFError, getpass.GetPassWarning):
        print("管理员初始化已取消。", file=sys.stderr)
        return 1
    except ValidationError:
        print("用户名、邮箱或密码格式不符合要求。", file=sys.stderr)
        return 1
    except AccountConflict:
        print("用户名或邮箱已被其他账号占用。", file=sys.stderr)
        return 1
    except (SQLAlchemyError, ValueError, RuntimeError):
        print("无法初始化管理员，请检查项目数据库配置和迁移状态。", file=sys.stderr)
        return 1
    print("管理员初始化完成。" if result.created else "此管理员已存在，密码保持原值。")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="TestFusion AI 管理命令")
    parser.add_argument("command", choices=["bootstrap-admin"])
    parser.parse_args()
    return interactive_bootstrap()


if __name__ == "__main__":
    raise SystemExit(main())
