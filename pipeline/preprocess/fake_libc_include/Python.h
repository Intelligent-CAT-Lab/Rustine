#include "_fake_defines.h"
#include "_fake_typedefs.h"

#define PyDoc_STRVAR(name, str) static const char name[] = str
typedef struct _object PyObject;
typedef struct PyMethodDef PyMethodDef;
typedef PyObject *(*PyCFunction)(PyObject *, PyObject *);
#define PyMODINIT_FUNC PyObject*
