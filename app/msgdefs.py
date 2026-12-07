"""MCAP에 넣을 ROS 2 메시지 정의 (ros2msg 형식).

로봇(Galactic)이 남기는 .db3 bag에는 메시지 정의가 들어 있지 않다. 브라우저 뷰어가 CDR 바이트를
해석하려면 정의가 필요하므로, 녹화하는 표준 타입의 정의를 여기 둔다.
출처: ROS 2 common_interfaces / rcl_interfaces (Apache-2.0). 주석은 뺐다.
"""

_SEP = "=" * 80

_TIME = """int32 sec
uint32 nanosec"""

_HEADER = """builtin_interfaces/Time stamp
string frame_id"""

_POINT_FIELD = """uint8 INT8    = 1
uint8 UINT8   = 2
uint8 INT16   = 3
uint8 UINT16  = 4
uint8 INT32   = 5
uint8 UINT32  = 6
uint8 FLOAT32 = 7
uint8 FLOAT64 = 8
string name
uint32 offset
uint8  datatype
uint32 count"""


def _bundle(main: str, deps: list[tuple[str, str]]) -> str:
    parts = [main]
    for name, text in deps:
        parts.append(f"{_SEP}\nMSG: {name}\n{text}")
    return "\n".join(parts)


MESSAGE_DEFINITIONS: dict[str, str] = {
    "sensor_msgs/msg/PointCloud2": _bundle(
        """std_msgs/Header header
uint32 height
uint32 width
sensor_msgs/PointField[] fields
bool    is_bigendian
uint32  point_step
uint32  row_step
uint8[] data
bool is_dense""",
        [("std_msgs/Header", _HEADER), ("builtin_interfaces/Time", _TIME),
         ("sensor_msgs/PointField", _POINT_FIELD)],
    ),
    "sensor_msgs/msg/CompressedImage": _bundle(
        """std_msgs/Header header
string format
uint8[] data""",
        [("std_msgs/Header", _HEADER), ("builtin_interfaces/Time", _TIME)],
    ),
}
