package com.usmanzade.gmx;

import android.util.Log;

import io.github.libxposed.api.XposedModule;
import io.github.libxposed.api.XposedModuleInterface;

import java.lang.reflect.Method;
import java.util.LinkedHashMap;
import java.util.Map;

public final class GmxModule extends XposedModule {

    private static final String TAG = "GMX";
    private static final String PACKAGE = "ir.ilmili.telegraph";

    private final Map<String, Outcome> outcomes = new LinkedHashMap<>();
    private boolean mainProcess;
    private boolean nativesInstalled;

    private static final class Outcome {
        int applied;
        int failed;
    }

    @Override
    public void onModuleLoaded(XposedModuleInterface.ModuleLoadedParam param) {
        mainProcess = PACKAGE.equals(param.getProcessName());
        if (!mainProcess) {
            detach();
        }
    }

    @Override
    public void onPackageReady(XposedModuleInterface.PackageReadyParam param) {
        if (!mainProcess || !param.isFirstPackage() || !PACKAGE.equals(param.getPackageName())) {
            return;
        }
        ClassLoader loader = param.getClassLoader();
        install(loader, false);
        if (!deferNatives(loader)) {
            installNatives(loader);
        }
    }

    private boolean deferNatives(ClassLoader loader) {
        Target anchor = Targets.ANCHOR;
        try {
            hook(new TargetResolver(loader).resolve(anchor)).intercept(chain -> {
                installNatives(loader);
                return chain.proceed();
            });
            return true;
        } catch (Throwable e) {
            log(Log.DEBUG, TAG, "anchor " + anchor.id + " unavailable, hooking native targets now: " + describe(e));
            return false;
        }
    }

    private void installNatives(ClassLoader loader) {
        if (nativesInstalled) return;
        nativesInstalled = true;
        install(loader, true);
        report();
        detach();
    }

    private void install(ClassLoader loader, boolean nativeTargets) {
        TargetResolver resolver = new TargetResolver(loader);
        for (Target target : Targets.CONSTANTS) {
            if (target.nativeMethod == nativeTargets) {
                replace(resolver, target);
            }
        }
    }

    private void replace(TargetResolver resolver, Target target) {
        Outcome outcome = outcomes.computeIfAbsent(target.group, group -> new Outcome());
        try {
            Method method = resolver.resolve(target);
            Object result = coerce(method.getReturnType(), target.value);
            hook(method).intercept(chain -> result);
            outcome.applied++;
            log(Log.DEBUG, TAG, "hook " + target.id + ": " + method.getDeclaringClass().getName()
                    + "#" + method.getName());
        } catch (Throwable e) {
            outcome.failed++;
            log(Log.DEBUG, TAG, "hook " + target.id + " failed: " + describe(e));
        }
    }

    private void report() {
        boolean anyApplied = false;
        boolean anyFailed = false;
        for (Outcome outcome : outcomes.values()) {
            anyApplied |= outcome.applied > 0;
            anyFailed |= outcome.failed > 0;
        }
        if (anyApplied && !anyFailed) {
            log(Log.INFO, TAG, "all hooks are applied");
            return;
        }
        outcomes.forEach(this::reportGroup);
        if (!anyApplied) {
            log(Log.WARN, TAG, "no hooks are applied, module is idle");
        }
    }

    private void reportGroup(String group, Outcome outcome) {
        String prefix = group + " premium is ";
        if (outcome.failed == 0) {
            log(Log.INFO, TAG, prefix + "applied");
        } else if (outcome.applied == 0) {
            log(Log.ERROR, TAG, prefix + "not applied");
        } else {
            log(Log.ERROR, TAG, prefix + "partially applied");
        }
    }

    private static String describe(Throwable e) {
        return e instanceof NoSuchMethodException ? e.getMessage() : e.toString();
    }

    private static Object coerce(Class<?> type, Object value) throws NoSuchMethodException {
        if (type == void.class) return null;
        int number = value instanceof Boolean ? ((Boolean) value ? 1 : 0) : ((Number) value).intValue();
        if (type == boolean.class) return number != 0;
        if (type == int.class) return number;
        if (type == long.class) return (long) number;
        throw new NoSuchMethodException("unsupported return type " + type.getName());
    }
}
