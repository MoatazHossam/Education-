-- Benchmark corpus — OS command injection (CWE-78), Haskell.
module Cmd where

import System.Process (callCommand, callProcess, system)

vulnShell :: String -> IO ()
vulnShell userInput = system ("ping " ++ userInput) >> return ()  -- BENCH-VULN: command_injection cwe=CWE-78

vulnCall :: String -> IO ()
vulnCall name = callCommand ("cat /var/log/" ++ name ++ ".log")   -- BENCH-VULN: command_injection cwe=CWE-78

safeArgs :: String -> IO ()
safeArgs host = callProcess "ping" ["-c", "1", host]              -- BENCH-SAFE: command_injection
