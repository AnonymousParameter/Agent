"""成员 A 的 CampusBench100 适配层。运行期间只需当前消息和已提交状态。"""

from .environment import current_event

__all__ = ["current_event"]
