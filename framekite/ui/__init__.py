"""Make the local Qt installation available to every panel and overlay."""
import sys

from framekite import LOCAL

QT = LOCAL / "qt"
if str(QT) not in sys.path:
    sys.path.insert(0, str(QT))
