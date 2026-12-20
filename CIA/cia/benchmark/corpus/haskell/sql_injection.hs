-- Benchmark corpus — SQL injection (CWE-89), Haskell.
module Dao where

import Database.HDBC (quickQuery', run)
import Data.String (fromString)

vulnConcat :: conn -> String -> IO ()
vulnConcat conn name =
  run conn (fromString ("SELECT * FROM users WHERE name = '" ++ name ++ "'")) [] >> return ()  -- BENCH-VULN: sql_injection cwe=CWE-89

safeParam :: conn -> String -> IO ()
safeParam conn name =
  run conn "SELECT * FROM users WHERE name = ?" [toSql name] >> return ()  -- BENCH-SAFE: sql_injection
