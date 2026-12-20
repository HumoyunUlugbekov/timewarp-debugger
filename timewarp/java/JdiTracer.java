import com.sun.jdi.*;
import com.sun.jdi.connect.*;
import com.sun.jdi.event.*;
import com.sun.jdi.request.*;
import java.io.*;
import java.util.*;

/**
 * Launches a Java program under the JDK's debug interface (JDI), steps through every line and
 * writes one JSON object per stop to stdout. timewarp reads these lines and turns them into
 * trace events. Protocol (one JSON object per line):
 *   {"frames":[{"name","path","line"},...bottom first],"vars":{...},"reason":"step|exception","text":"..."}
 *   {"out":"text the program wrote"}       {"done":true}
 * Usage: JdiTracer <classpath> <sourceRoot> <mainClass> [args...]
 */
public class JdiTracer {
    static final String[] EXCLUDES = {"java.*", "javax.*", "jdk.*", "sun.*", "com.sun.*", "kotlin.*", "scala.*"};
    static PrintStream out;
    static String sourceRoot;
    static VirtualMachine vm;
    static EventRequestManager erm;
    static final List<MethodEntryRequest> entryRequests = new ArrayList<>();
    static StepRequest currentStep;

    public static void main(String[] argv) throws Exception {
        out = new PrintStream(new FileOutputStream(FileDescriptor.out), true, "UTF-8");
        String classpath = argv[0];
        sourceRoot = new File(argv[1]).getCanonicalPath();
        String mainClass = argv[2];
        StringBuilder mainArgs = new StringBuilder(mainClass);
        for (int i = 3; i < argv.length; i++) mainArgs.append(' ').append('"').append(argv[i].replace("\"", "\\\"")).append('"');

        LaunchingConnector connector = Bootstrap.virtualMachineManager().defaultConnector();
        Map<String, Connector.Argument> args = connector.defaultArguments();
        args.get("main").setValue(mainArgs.toString());
        args.get("options").setValue("-cp \"" + classpath + "\"");
        vm = connector.launch(args);
        pump(vm.process().getInputStream());  // the program's stdout only (the JVM's own notices go to stderr)
        vm.process().getErrorStream().close();

        erm = vm.eventRequestManager();
        ClassPrepareRequest prepare = erm.createClassPrepareRequest();
        prepare.enable();
        ExceptionRequest exc = erm.createExceptionRequest(null, false, true);  // uncaught only
        exc.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        exc.enable();

        EventQueue queue = vm.eventQueue();
        boolean running = true;
        try {
            while (running) {
                EventSet set = queue.remove();
                for (Event event : set) {
                    if (event instanceof ClassPrepareEvent) {
                        ReferenceType type = ((ClassPrepareEvent) event).referenceType();
                        if (type.name().equals(mainClass)) {
                            Method main = type.methodsByName("main").get(0);
                            BreakpointRequest bp = erm.createBreakpointRequest(main.allLineLocations().get(0));
                            bp.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
                            bp.enable();
                        }
                        if (isUserType(type)) {  // remember how to notice user code being entered from library code
                            MethodEntryRequest mer = erm.createMethodEntryRequest();
                            mer.addClassFilter(type);
                            mer.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
                            entryRequests.add(mer);
                        }
                    } else if (event instanceof BreakpointEvent) {
                        BreakpointEvent be = (BreakpointEvent) event;
                        erm.deleteEventRequest(be.request());
                        advance(be.thread());
                    } else if (event instanceof StepEvent) {
                        erm.deleteEventRequest(((StepEvent) event).request());
                        advance(((StepEvent) event).thread());
                    } else if (event instanceof MethodEntryEvent) {
                        // user code was entered from library code (a callback): follow it
                        setEntryRequests(false);
                        if (currentStep != null) { erm.deleteEventRequest(currentStep); currentStep = null; }
                        createStep(((MethodEntryEvent) event).thread(), StepRequest.STEP_INTO);
                    } else if (event instanceof ExceptionEvent) {
                        ExceptionEvent ee = (ExceptionEvent) event;
                        stop(ee.thread(), "exception", ee.exception().referenceType().name());
                    } else if (event instanceof VMDeathEvent || event instanceof VMDisconnectEvent) {
                        running = false;
                    }
                }
                if (running) set.resume();
            }
        } catch (VMDisconnectedException ignored) {
        }
        out.println("{\"done\":true}");
        System.exit(0);
    }

    /** A step finished: record it if we are in user code and keep stepping, else get out of library code. */
    static void advance(ThreadReference thread) {
        setEntryRequests(false);
        if (stop(thread, "step", null)) {
            createStep(thread, StepRequest.STEP_INTO);
        } else {
            setEntryRequests(true);
            createStep(thread, StepRequest.STEP_OUT);
        }
    }

    static void createStep(ThreadReference thread, int depth) {
        StepRequest req = erm.createStepRequest(thread, StepRequest.STEP_LINE, depth);
        req.addCountFilter(1);
        req.setSuspendPolicy(EventRequest.SUSPEND_EVENT_THREAD);
        req.enable();
        currentStep = req;
    }

    static void setEntryRequests(boolean on) {
        for (MethodEntryRequest r : entryRequests) r.setEnabled(on);
    }

    static boolean isUserType(ReferenceType type) {
        if (excluded(type.name())) return false;
        try {
            for (String sp : type.sourcePaths(vm.getDefaultStratum()))
                if (new File(sourceRoot, sp).exists()) return true;
        } catch (AbsentInformationException ignored) {
        }
        return false;
    }

    static boolean excluded(String type) {
        for (String ex : EXCLUDES) if (type.startsWith(ex.substring(0, ex.length() - 1))) return true;
        return false;
    }

    /** Writes the stop; returns false when the thread is not in user code. */
    static boolean stop(ThreadReference thread, String reason, String text) {
        try {
            List<StackFrame> frames = thread.frames();  // top first
            List<String> shaped = new ArrayList<>();
            StackFrame top = null;
            for (StackFrame f : frames) {
                Location loc = f.location();
                String type = loc.declaringType().name();
                if (excluded(type)) continue;
                String path;
                try {
                    path = new File(sourceRoot, loc.sourcePath()).getPath();
                } catch (AbsentInformationException e) {
                    continue;
                }
                if (!path.startsWith(sourceRoot + File.separator)) continue;
                if (top == null) {
                    if (f != frames.get(0)) return false;  // the top frame is library code: not a stop for us
                    top = f;
                }
                String simple = type.substring(type.lastIndexOf('.') + 1);
                shaped.add("{\"name\":" + q(simple + "." + loc.method().name()) + ",\"path\":" + q(path)
                        + ",\"line\":" + loc.lineNumber() + "}");
            }
            if (top == null) return false;
            Collections.reverse(shaped);
            StringBuilder vars = new StringBuilder("{");
            try {
                // Read every value first: calling toString() inside the program resumes the thread
                // for a moment, which invalidates this StackFrame.
                List<LocalVariable> locals = top.visibleVariables();
                Map<LocalVariable, Value> values = top.getValues(locals);
                boolean first = true;
                for (LocalVariable v : locals) {
                    if (!first) vars.append(',');
                    first = false;
                    vars.append(q(v.name())).append(':').append(q(cut(fmt(values.get(v), thread, 0))));
                }
            } catch (AbsentInformationException ignored) {
            }
            vars.append('}');
            out.println("{\"frames\":[" + String.join(",", shaped) + "],\"vars\":" + vars + ",\"reason\":" + q(reason)
                    + (text != null ? ",\"text\":" + q(text) : "") + "}");
            return true;
        } catch (IncompatibleThreadStateException | RuntimeException e) {
            System.err.println("timewarp: could not read a stop: " + e);
            return false;  // thread not inspectable right now: skip this stop
        }
    }

    static String fmt(Value v, ThreadReference thread, int depth) {
        if (v == null) return "null";
        if (v instanceof CharValue) return "'" + ((CharValue) v).value() + "'";
        if (v instanceof PrimitiveValue) return v.toString();
        if (v instanceof StringReference) return "\"" + ((StringReference) v).value() + "\"";
        if (v instanceof ArrayReference) {
            ArrayReference a = (ArrayReference) v;
            StringBuilder sb = new StringBuilder("[");
            int n = Math.min(a.length(), 10);
            for (int i = 0; i < n; i++) sb.append(i > 0 ? ", " : "").append(fmt(a.getValue(i), thread, depth + 1));
            return sb.append(a.length() > n ? ", …]" : "]").toString();
        }
        ObjectReference o = (ObjectReference) v;
        try {  // let the object describe itself, like a debugger's variables view does
            Method toString = o.referenceType().methodsByName("toString", "()Ljava/lang/String;").get(0);
            Value s = o.invokeMethod(thread, toString, Collections.emptyList(), ObjectReference.INVOKE_SINGLE_THREADED);
            if (s instanceof StringReference) {
                String text = ((StringReference) s).value();
                if (text.matches("[\\w.$]+@[0-9a-f]+")) return describeFields(o, thread, depth);
                return text;
            }
        } catch (Exception ignored) {
        }
        return o.referenceType().name();
    }

    /** Objects that only have the default toString: show their class and fields instead of a hash code. */
    static String describeFields(ObjectReference o, ThreadReference thread, int depth) {
        String name = o.referenceType().name();
        name = name.substring(name.lastIndexOf('.') + 1);
        if (depth > 0) return name;
        StringBuilder sb = new StringBuilder(name).append('{');
        int shown = 0;
        for (Field f : o.referenceType().visibleFields()) {
            if (f.isStatic()) continue;
            if (shown++ == 6) { sb.append(", …"); break; }
            if (shown > 1) sb.append(", ");
            sb.append(f.name()).append('=').append(fmt(o.getValue(f), thread, depth + 1));
        }
        return sb.append('}').toString();
    }

    static String cut(String s) {
        s = s.replaceAll("\\s+", " ");
        return s.length() <= 80 ? s : s.substring(0, 79) + "…";
    }

    static String q(String s) {
        StringBuilder sb = new StringBuilder("\"");
        for (char c : s.toCharArray()) {
            switch (c) {
                case '"': sb.append("\\\""); break;
                case '\\': sb.append("\\\\"); break;
                case '\n': sb.append("\\n"); break;
                case '\r': sb.append("\\r"); break;
                case '\t': sb.append("\\t"); break;
                default: if (c < 0x20) sb.append(String.format("\\u%04x", (int) c)); else sb.append(c);
            }
        }
        return sb.append('"').toString();
    }

    static void pump(InputStream in) {
        Thread t = new Thread(() -> {
            try (Reader r = new InputStreamReader(in, "UTF-8")) {
                char[] buf = new char[4096];
                int n;
                while ((n = r.read(buf)) > 0) {
                    synchronized (out) { out.println("{\"out\":" + q(new String(buf, 0, n)) + "}"); }
                }
            } catch (IOException ignored) {
            }
        });
        t.setDaemon(true);
        t.start();
    }
}
